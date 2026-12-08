# Patient chat (frontend)

The patient chat is a second page of the front-end app: `frontend/chat.html`, code in `frontend/src/chat/`. Run it with `npm run dev` and open `/chat.html`.

## What the page does

- Shows a privacy notice first (plan section 12). Chat text goes to an AI provider; names and phone numbers do not.
- Shows the emergency line (112 or 108) on every screen, and again as an alert when a turn fails.
- Lists branches from `GET /branches`, so a branch an admin adds is offered with no code change (E2E-15).
- Confirm, Discard and Hold again are buttons that call the backend (`/holds/{id}/...` or `/pending-actions/{id}/...`). Typed words never confirm. The confirmation text is the server's, shown as is.
- Phone verification and adding a dependent are host forms that call `/auth/otp/*` and `/profiles`. Nothing from them goes through chat.
- Keeps nothing in the browser. The session token is in memory. An ended session, or New chat, clears the screen.

## Turn stream contract

`POST /assistant/turn` with `{"message": "...", "branch_id": 1}` and an optional `Authorization: Bearer <session token>`. The reply is `application/x-ndjson`, one JSON event per line:

| type | fields | shown as |
| --- | --- | --- |
| `progress` | `text` | a short status line until text arrives |
| `text` | `delta` | the assistant's reply, appended as it streams |
| `chips` | `items` | quick-reply buttons that send their text |
| `ui` | `component` | `appointment` card (`kind` `hold` or `change`, `id`, `doctor_name`, `label`, `profile_label`, `patient_name`) or `dependent_form` |
| `emergency` | `text` | the emergency card, server text |
| `otp_required` | none | the verification step; after it, the same message is sent again with the new session |
| `done` | none | end of the turn |

`patient_name` is joined by the server for the card only (plan 8.4); the model never sees it and chat text carries none.

The assistant library does not yet have this HTTP endpoint. The browser tests stub it.
