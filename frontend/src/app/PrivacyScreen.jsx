import { useState } from "react";
import OtpStep from "../chat/OtpStep.jsx";
import legal from "../legal-text.json";
import DeleteData from "../privacy/DeleteData.jsx";
import Memory from "../privacy/Memory.jsx";
import Notice from "../privacy/Notice.jsx";
import SmsReminders from "../privacy/SmsReminders.jsx";

const VIEWS = { memory: Memory, delete: DeleteData, sms: SmsReminders, notice: Notice };

// The pages of /privacy.html (#172) as screens of the shell (#221). The pages and their rules are the
// same files; only the sign-in, the notifications and the menu are the shell's. The notice is public,
// the others ask for the phone code first.
export default function PrivacyScreen({ view, title, heading, signedIn, call, onVerified, onDeleted }) {
  const [deleted, setDeleted] = useState(false); // keeps the confirmation on screen after the sign-out
  const View = VIEWS[view];
  return (
    <div className="mx-auto max-w-2xl space-y-4">
      <p className="text-xs text-slate-700">{legal.draftLabel}</p>
      {view === "notice" || signedIn || deleted ? (
        <View
          heading={heading}
          call={call}
          onDeleted={() => {
            setDeleted(true);
            onDeleted();
          }}
        />
      ) : (
        <>
          <h1 ref={heading} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
            {title}
          </h1>
          <OtpStep prompt={legal.site.signInPrompt} onVerified={onVerified} />
        </>
      )}
    </div>
  );
}
