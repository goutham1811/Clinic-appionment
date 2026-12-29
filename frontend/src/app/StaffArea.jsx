import { useEffect, useState } from "react";
import { ApiContext } from "../api-context.js";
import Inbox from "../Inbox.jsx";
import Schedule from "../Schedule.jsx";
import PatientManagement from "./PatientManagement.jsx";
import StaffAppointments from "./StaffAppointments.jsx";
import StaffDashboard from "./StaffDashboard.jsx";
import text from "./app-text.json";

// The staff screens inside the shell. It stays mounted for the whole session, with `view` null while
// another kind of screen is shown, so the open ticket and its reply draft survive.
export default function StaffArea({ view, call, branchId, dashboardHeading }) {
  const [inboxOpened, setInboxOpened] = useState(false);
  const [timeZone, setTimeZone] = useState(null);
  const [branchError, setBranchError] = useState("");
  useEffect(() => {
    call(`/branches/${branchId}`)
      .then((branch) => setTimeZone(branch.timezone))
      .catch(() => setBranchError(text.branchError));
  }, [call, branchId]);
  if (view === "inbox" && !inboxOpened) setInboxOpened(true);

  return (
    <ApiContext.Provider value={call}>
      {view === "dashboard" && <StaffDashboard call={call} heading={dashboardHeading} />}
      {view === "appointments" && <StaffAppointments call={call} heading={dashboardHeading} timeZone={timeZone} branchError={branchError} />}
      {view === "patients" && <PatientManagement call={call} heading={dashboardHeading} timeZone={timeZone} branchError={branchError} />}
      {inboxOpened && <Inbox as="div" active={view === "inbox"} timeZone={timeZone} branchError={branchError} />}
      {view === "schedule" && <Schedule as="div" timeZone={timeZone} branchError={branchError} />}
    </ApiContext.Provider>
  );
}
