// An admin or unknown account belongs to no branch: its times are shown in the clinic's timezone.
export const CLINIC_TIMEZONE = "Asia/Kolkata";

// A stored UTC time as the full date and time in a branch's timezone, with the timezone named.
export const fullWhen = (iso, timezone) =>
  new Intl.DateTimeFormat("en-IN", {
    timeZone: timezone ?? CLINIC_TIMEZONE,
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZoneName: "short",
  }).format(new Date(iso));
