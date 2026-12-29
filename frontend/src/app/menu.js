import adminText from "../admin/admin-text.json";
import legal from "../legal-text.json";
import text from "./app-text.json";

// The one role-to-menu table. A menu entry has one or more screens, and its link opens the first. A
// screen with a `view` is an existing one, mounted by that role's area; one with a `privacy` page is
// mounted by PrivacyScreen; one with `appointments` is MyAppointments, and with `figures`
// PatientDashboard. The patient chat has none of these: it stays mounted beside them.
// This is presentation only: the server checks the role on every request (plan section 12).
const entry = (label, path) => ({ label, screens: [{ path, title: label }] });
const group = (label, area, views, titles) => ({
  label,
  screens: views.map((view) => ({ path: `${area}/${view}`, title: titles[view], view })),
});
const staff = (label, views, titles) => group(label, "staff", views, titles);
const admin = (label, views) => group(label, "admin", views, adminText.nav);

const PRIVACY_TITLES = { memory: legal.memory.title, delete: legal.deletion.title, sms: legal.consent.title, notice: legal.notice.title };
const privacy = (...pages) => ({
  label: "Privacy",
  screens: pages.map((page) => ({ path: `privacy/${page}`, title: PRIVACY_TITLES[page], privacy: page })),
});

export const MENUS = {
  visitor: [
    entry("Patient Chat", "patient/chat"),
    privacy("notice", "memory", "delete", "sms"), // the notice first: it needs no sign-in
    entry("Patient sign-in", "sign-in/patient"),
    entry("Staff sign-in", "sign-in/staff"),
  ],
  patient: [
    { label: "Dashboard", screens: [{ path: "patient/dashboard", title: text.dashboard.title, figures: true }] },
    entry("Patient Chat", "patient/chat"),
    { label: "My Appointments", screens: [{ path: "patient/appointments", title: text.appointments.title, appointments: true }] },
    privacy("memory", "delete", "sms", "notice"),
  ],
  staff: [
    staff("Dashboard", ["dashboard"], { dashboard: "Dashboard" }),
    staff("Appointments", ["appointments"], { appointments: text.staffAppointments.title }),
    staff("Patient Management", ["patients"], { patients: text.patientManagement.title }),
    staff("Staff Schedule", ["schedule", "inbox"], { schedule: "Schedule", inbox: "Inbox" }),
    privacy("notice"),
  ],
  admin: [
    group("Dashboard", "admin", ["dashboard"], { dashboard: "Dashboard" }),
    group("Appointments", "admin", ["appointments"], { appointments: "Appointments" }), // counts only (decision 34)
    admin("Staff Management", ["users"]),
    admin("Doctor Management", ["doctors"]),
    admin("Services and Pricing", ["services"]),
    admin("Reports", ["reports", "monitoring"]),
    {
      label: "Privacy Management",
      screens: [...admin("", ["retention"]).screens, { path: "admin/notice", title: PRIVACY_TITLES.notice, privacy: "notice" }, ...admin("", ["audit"]).screens],
    },
    admin("Settings", ["branches", "shifts", "policies", "alerts"]),
  ],
};

// A staff sign-in address may name the screen to open afterwards: "#/sign-in/staff?next=admin/users".
export const NEXT = "?next=";
// The address of My Appointments may name one of them: "#/patient/appointments?appointment=13".
export const APPOINTMENT = "?appointment=";

export const homeOf = (role) => `#/${MENUS[role][0].screens[0].path}`;

const find = (role, path) => {
  for (const item of MENUS[role]) {
    const screen = item.screens.find((s) => s.path === path);
    if (screen) return { item, screen };
  }
  return null;
};

// What an address shows to a role: a screen of its own menu, a sign-in form, a refusal for a screen of
// another role's menu, or nothing known.
export function resolve(role, hash) {
  const path = hash.split("?")[0].replace(/^#?\/?/, "") || MENUS[role][0].screens[0].path;
  const own = find(role, path);
  if (path.startsWith("sign-in/") && find("visitor", path)) return { kind: "sign-in", who: path.slice("sign-in/".length), item: own?.item };
  if (own) return { kind: "screen", ...own };
  return { kind: Object.keys(MENUS).some((other) => find(other, path)) ? "denied" : "not-found" };
}

// Where a sign-in leads: the screen its address names, if that role has it, or else the role's first one.
export function afterSignIn(role, hash) {
  const next = `#/${hash.split(NEXT)[1] ?? ""}`;
  return next !== "#/" && resolve(role, next).kind === "screen" ? next : homeOf(role);
}
