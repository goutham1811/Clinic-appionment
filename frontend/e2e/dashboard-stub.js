// Synthetic answers of GET /admin/dashboard and GET /staff/dashboard, in the shape of
// backend/app/dashboard.py. Every figure is different, so a test sees which one is where.
export const NORTH = {
  branch_id: 1,
  name: "Clinic North",
  date: "2026-03-04",
  counts: { appointments: 21, upcoming: 34, awaiting_patient_confirmation: 3, completed: 9, cancelled: 4, no_show: 2, doctors: 5, staff_accounts: 7, patients: 58 },
};
export const SOUTH = {
  branch_id: 2,
  name: "Clinic South",
  date: "2026-03-04",
  counts: { appointments: 10, upcoming: 16, awaiting_patient_confirmation: 1, completed: 8, cancelled: 0, no_show: 1, doctors: 6, staff_accounts: 12, patients: 43 },
};
// The sums, except patients: every profile once, which is not the sum of the branches (101).
export const CLINIC = {
  overall: { appointments: 31, upcoming: 50, awaiting_patient_confirmation: 4, completed: 17, cancelled: 4, no_show: 3, doctors: 11, staff_accounts: 19, patients: 1240 },
  branches: [NORTH, SOUTH],
};
export const NO_COUNTS = Object.fromEntries(Object.keys(CLINIC.overall).map((key) => [key, 0]));
