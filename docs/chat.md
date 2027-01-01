# Patient chat (frontend)

The patient chat is the Patient Chat screen of [the unified app](unified-app.md), at `/#/patient/chat`, and the first screen a visitor sees. The code is in `frontend/src/chat/`. The older address `/chat.html` redirects to it.

## Inside the unified app

`frontend/src/app/App.jsx` mounts `Chat` (issue #219):

- The app draws the one `main`, the `h1` and the emergency line, which stays above the menu and the phone drawer. The chat fills the content area.
- The chat stays mounted while another screen is shown, so the conversation and the draft are kept.
- Verifying the phone inside the chat signs the patient in to the app and keeps the conversation. New chat, or a session the server ended, signs the patient out of the app too.
- Sign-out, and signing in anywhere else in the app (a sign-in screen or a Privacy page, see `docs/privacy.md`), clear the conversation. The chat is never mounted for staff or admins.
- The top bar says that the clinic has the patient's request, or is handling it, while one is open (issue #233). It is asked for at sign-in, after each reply, after "Ask the clinic to contact me" and when its link is followed, and never on a timer: each request restarts the session's idle time, and staff replies send no SMS while the session is in use. So it can be out of date until the next of these. It shows the state only, never the reason or any message.

## What the page does

- Shows a privacy notice first (plan section 12). Chat text goes to an AI provider; names and phone numbers do not.
- The app shows the emergency line (112 or 108) on every screen, and the chat repeats it as an alert when a turn fails.
- Lists branches from `GET /branches`, so a branch an admin adds is offered with no code change (E2E-15).
- Confirm, Discard and Hold again are buttons that call the backend (`/holds/{id}/...` or `/pending-actions/{id}/...`). Typed words never confirm. The confirmation text is the server's, shown as is.
- Phone verification and adding a dependent are host forms that call `/auth/otp/*` and `/profiles`. Nothing from them goes through chat.
- Keeps nothing in the browser. The session token is in memory. An ended session, or New chat, clears the screen.

## Turn stream contract

`POST /assistant/turn` with `{"message": "...", "branch_id": 1}` (`branch_id` is required; the message is 1 to 2000 characters) and an optional `Authorization: Bearer <session token>`. The reply is `application/x-ndjson`, one JSON event per line:

| type | fields | shown as |
| --- | --- | --- |
| `emergency` | `text` | the emergency card, server text. Sent first, on every urgent message |
| `text` | `delta` | the assistant's reply (one event per turn today) |
| `chips` | `items` | quick-reply buttons that send their text. Offered times become chips |
| `ui` | `component` | `appointment` card (`kind` `hold`, `id` the hold id as a string, `doctor_name`, `label`, `profile_label`, `patient_name`, `actions`) |
| `ui` | `component` | `handoff_offer` (`branch_id`, `reason_code` `agent_error`), sent with the unavailable message (the branch phone, never model wording) when the orchestrator or a specialist the turn needs is disabled, or the rollout state cannot be read; also `reason_code` `patient_request` for a signed-in patient whose non-English message no specialist acted on (the reply carries the branch phone; anonymous visitors get the phone only) |
| `ui` | `component` | `handoff_status`, the card "Clinic contact": the server's `message` and a call link to `branch_phone`. Sent in two cases. On an urgent message from a verified patient, with the ticket it opened (`handoff_id`, `priority`, `message` the desk's notice, `branch_phone`). And while a handoff ticket is open, when it has had no staff reply for 15 minutes during staffed hours, or from the moment the desk opens for a ticket queued overnight (plan D4): `branch_phone`, `emergency_line` (`"112 or 108"` on an urgent ticket, else `null`) and `message` ("We have not been able to reply yet. You can call the branch on ...", led by the emergency line on an urgent ticket). That second turn has no `text` event, because the assistant stays out while a ticket is open, so this card is all the patient sees and it must always be shown |
| `ui` | `component` | `resume` (`actions` `["resume_booking"]`, `resume_token`, `resume_until`), the "Resume booking" button after an urgent message released a hold (plan D51). The endpoint forwards it, but this backend never sends it yet: the release returns no resume token and there is no resume endpoint, so the page shows nothing for it |
| `ui` | `component` | `service` (`name`, `duration_min`, `prep_instructions`, `price`, `currency`, `price_kind` `from` or `doctor`, and `doctor_name` with a doctor's own price), from the FAQ Agent's `present_service`. The backend reads the price and duration again, so they are never the model's words. Shown as plain text: the name, the duration, "Price: from INR 650.00" or "Price with Dr. ...: INR 800.00", and "Preparation: ..." when there is any |
| `ui` | `component` | `policy` (`key`, `title`, `body`), from the FAQ Agent's `present_policy`, the server's policy text. Shown as plain text: the title, then the body when there is one |
| `anon_session` | `token` | anonymous only, when the server issues a new session id; the page keeps it and sends it back in the `X-Anonymous-Session` header. Not shown |
| `branch` | `branch_id` | sent when the branch in effect differs from the `branch_id` of the request, because the patient named another in chat. The page sets the Branch box to it, unless the patient picked a different one while waiting. Not shown otherwise |
| `otp_required` | none | the verification step; after it, the same message is sent again with the new session |
| `done` | none | end of the turn |

The page also understands `progress` and a `dependent_form` component. The endpoint does not send them yet.

The page shows nothing for any other `ui` component. What the assistant makes but the endpoint does not send:

- `slots` are not sent as a component: they become a `chips` event.
- `emergency_card`, for an urgent ticket opened by a tool call. The endpoint drops it too; on an urgent turn the same server guidance is in the `text` event.

`patient_name` is joined by the server for the card only (plan 8.4); the model never sees it and chat text carries none.

Rules the endpoint keeps:

- The urgent pre-screen runs on every message before the orchestrator. An urgent turn sends the `emergency` event and no booking action.
- A booking or change is confirmed only by the Confirm button (`/holds/{id}/confirm`). Typed words never confirm. No confirm or discard tool is in any agent's list.
- No token means an anonymous session, which reaches only the orchestrator and the FAQ Agent. A booking request from it gets `otp_required`.
- Anonymous caps (plan D41, D48, D49), all configurable: 20 messages per anonymous session, 100 per client IP per hour across sessions, and a 1,000 per day budget for all anonymous chat (a placeholder). Over a cap the server answers by itself with no model call (no orchestrator, FAQ Agent or classifier): the branch phone and the 112 / 108 line, plus an OTP offer (`otp_required`) for the session cap. The IP cap says "Too many requests from this network". The urgent keyword stage runs first on every message: an urgent message gets the full emergency card, is not counted and is never capped. Verified sessions are not counted. A visitor who drops the session token only gets a new id; the IP and daily caps still bind. The counters live in Redis (in memory if Redis is down) and are separate from the OTP limits.
- A token that is dead or unknown gets `401` with code `session_expired`.
- `503` with code `assistant_unavailable` when the server has no model or classifier configured. Its `message` names the branch phone, and the chat page shows it. If the model call fails during a turn, the turn is a normal stream whose text gives the same phone number (and the emergency card, when urgent). A staged hold can still be confirmed with its button. See `docs/runbook.md`.
- Logs hold metadata only (route, urgent, authenticated). No message text, name or phone. Each turn also writes `agent_runs` rows and counters; see `docs/runbook.md`.

## Browser tests

`frontend/e2e/chat.spec.js` stubs the endpoint. `frontend/e2e/app-shell.spec.js` covers the chat inside the unified app, also stubbed. `frontend/e2e/chat-live.spec.js` does not: Playwright starts `backend/e2e_server.py`, the real app on real PostgreSQL with a scripted model, a scripted urgency classifier, a fake clock and the fake SMS provider, so no model key is needed. It exposes `GET /__e2e/last-sms` for the test only. Install the backend (`pip install -e '../backend[dev]' -e ../assistant`) and start PostgreSQL and Redis first. `E2E_DATABASE_URL` and `E2E_REDIS_URL` override the defaults.
