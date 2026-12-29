import { MENUS, NEXT } from "./app/menu.js";

// The older pages' addresses (chat.html, privacy.html, admin.html and app.html) are kept as pages that
// only send the browser on, so no server rule is needed in development or in the build (issue #237).
// Each page names itself in `data-moved`; its hash route becomes the matching address of the one app.
const known = (role, path) => MENUS[role].some((item) => item.screens.some((s) => s.path === path));
const STAFF_SIGN_IN = "#/sign-in/staff";
const TO = {
  app: () => window.location.hash,
  chat: () => "#/patient/chat",
  privacy: (page) => `#/privacy/${known("visitor", `privacy/${page}`) ? page : "memory"}`,
  // Every admin page needs a sign-in first, so the page that was asked for goes along.
  admin: (page) => (known("admin", `admin/${page}`) ? `${STAFF_SIGN_IN}${NEXT}admin/${page}` : STAFF_SIGN_IN),
};

// `replace` leaves no entry in the history, so Back does not come here again.
window.location.replace(`/${TO[document.body.dataset.moved](window.location.hash.replace(/^#\/?/, ""))}`);
