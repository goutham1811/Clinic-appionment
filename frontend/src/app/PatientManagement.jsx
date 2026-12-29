import { useCallback, useRef } from "react";
import { WalkInBooking } from "../Schedule.jsx";
import text from "./app-text.json";
import { AnswerState, DashboardPage, Section, useAnswer } from "./Dashboard.jsx";

const t = text.patientManagement;
const nothing = () => {};

// What front-desk staff can already do for a patient, on one screen (issue #238). It has no patient list,
// search or profile, and no phone-number change: staff see no patient identity.
export default function PatientManagement({ call, heading, timeZone, branchError }) {
  const walkIn = useRef(null);
  const answer = useAnswer(useCallback(() => call("/staff/doctors"), [call]), walkIn);
  const doctors = answer.data?.doctors.filter((d) => d.active);

  return (
    <DashboardPage heading={heading} title={t.title}>
      <p className="text-sm text-slate-700">{t.intro}</p>
      <Section title={t.walkIn.title} titleRef={walkIn}>
        <p className="text-sm text-slate-700">{t.walkIn.body}</p>
        <p role="alert" className={branchError ? "rounded border border-red-300 bg-red-50 p-2 text-red-800" : ""}>
          {branchError}
        </p>
        <AnswerState answer={answer} failed={t.walkIn.failed} />
        {doctors?.length === 0 && <p className="text-slate-700">{t.walkIn.none}</p>}
        {doctors?.length > 0 && <WalkInBooking doctors={doctors} timeZone={timeZone} onBooked={nothing} />}
      </Section>
      <Section title={t.inbox.title}>
        <p className="text-sm text-slate-700">{t.inbox.body}</p>
        <a href="#/staff/inbox" className="inline-flex min-h-11 items-center text-accent underline focus:outline-2 focus:outline-offset-2 focus:outline-accent">
          {t.inbox.open}
        </a>
      </Section>
    </DashboardPage>
  );
}
