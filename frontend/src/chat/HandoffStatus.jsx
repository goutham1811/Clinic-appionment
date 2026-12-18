// Where a handoff ticket stands, in the server's words: the desk's message on an urgent ticket, the
// closed-desk notice, or, after 15 minutes with no staff reply, the branch phone (plan D4). That
// last turn has no reply text, so this card is all the patient sees: it must always show.
export default function HandoffStatus({ status }) {
  return (
    <section role="status" aria-label="Clinic contact" className="space-y-2 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm">
      {status.message && <p className="whitespace-pre-line">{status.message}</p>}
      {status.branch_phone && (
        <a className="inline-flex min-h-11 items-center rounded-full border border-teal-700 px-3 text-teal-800" href={`tel:${status.branch_phone}`}>
          Call the branch: {status.branch_phone}
        </a>
      )}
    </section>
  );
}
