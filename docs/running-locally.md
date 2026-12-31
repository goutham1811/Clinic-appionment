# Running it locally

A fresh clone to a working local stack: backend, Celery worker, the unified app, demo
logins, the sign-in code for a patient, and every test suite. Everything here is local only. The
passwords, phones and secrets are invented and published in this file, so none of it may ever
point at real data, a real SMS provider or a hosted environment.

Needs Python 3.11+, Node 22+ and Docker.

## 1. PostgreSQL and Redis

First check that nothing else holds the ports this guide uses (a clash makes the app and
`curl localhost:8000/...` talk to the wrong server):

```bash
ss -ltnp | grep -E ':8000|:5432|:6379'
```

```bash
docker compose up -d db redis     # PostgreSQL 16 on 5432 (also creates clinic_test) and Redis 7 on 6379
```

If those ports are taken, run your own containers on other ports and set `DATABASE_URL` and
`REDIS_URL` to match (and `TEST_DATABASE_URL` / `TEST_REDIS_URL` for the tests).

## 2. Install

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]' -e ../assistant     # the backend imports the assistant package at startup
cp ../.env.example .env                      # the defaults match docker-compose.yml
```

The safe example `.env` is `.env.example`. For this guide these lines matter:

```
ENVIRONMENT=local
DATABASE_URL=postgresql+psycopg://clinic:clinic@localhost:5432/clinic
REDIS_URL=redis://localhost:6379/0
SMS_PROVIDER=fake
ASSISTANT_MODE=local-scripted      # uncomment to chat without a model key (section 6)
```

No key is needed for anything in this guide except the optional
[chat with the real model](#7-chat-with-the-real-model) and
[chat with a free model through OpenRouter](#8-chat-with-a-free-model-through-openrouter).
[A model on your computer](#9-chat-with-a-model-on-your-computer) needs Ollama but no key. Leave
`ANTHROPIC_API_KEY` unset.

## 3. Schema, demo clinic and demo logins

```bash
alembic upgrade head              # schema, default policies, retention rows
python -m seed.load               # 2 branches, 10 specialties, 30 doctors (safe to repeat)
python -m seed.dev_users          # one staff user, one admin, three demo patients (safe to repeat)
```

`seed.dev_users` refuses to run unless `ENVIRONMENT=local`, and the app never imports it, so no
server can create these accounts. It prints the logins and the authenticator (TOTP) secrets.

| Who | Login | Password | Second factor |
|---|---|---|---|
| Staff (first branch) | `staff@clinic.invalid` | `demo-password-123` | authenticator code |
| Admin | `admin@clinic.invalid` | `demo-password-123` | authenticator code |
| Patient 1 (has a child profile) | phone `+910000007001` | none: a code by SMS | |
| Patient 2 | phone `+910000007002` | none: a code by SMS | |
| Patient 3 | phone `+910000007003` | none: a code by SMS | |

Current authenticator code, with no phone app needed (each code is accepted once, so wait for the
next 30-second code if a login says the code was used):

```bash
python -m seed.dev_users code staff
python -m seed.dev_users code admin
```

To use a phone app instead, add the printed secret to it as a time-based (TOTP) entry.
A code shown as `215 649` or `215-649` works as typed; the login ignores spaces and dashes.

If a login fails with the same 401 each time, check these in order:

- **Key.** The backend and `python -m seed.dev_users` must use the same `MFA_ENCRYPTION_KEY`.
  They do if neither sets it. If they differ, `seed.dev_users` prints one line saying so and exits
  with 1; use the same key for both, or reset the local database.
- **Lockout.** Five wrong attempts lock the account for 15 minutes. Running
  `python -m seed.dev_users` again clears the lockout.
- **Used code.** Each code is accepted once; wait for the next 30-second code.

## 4. Run the backend and the worker

```bash
uvicorn app.main:app_factory --factory --reload          # http://localhost:8000
celery -A app.jobs.celery_app.celery_app worker --beat --loglevel=INFO    # second terminal
```

`curl localhost:8000/health` checks PostgreSQL and Redis. The worker runs the scheduled jobs
(retention, handoff auto-close, pending cleanup, SMS reminders). `docker compose up` runs the
backend and worker in containers instead; it builds from the repository root because the image
includes the `assistant/` package.

## 5. Run the front end

```bash
cd frontend
npm ci
npm run dev                       # http://localhost:5173, proxies to the backend on port 8000
```

If the backend is not on port 8000, start the front end with `BACKEND_URL=http://localhost:<port> npm run dev`.

Everything is in one app at http://localhost:5173/, with a menu for each role. The menus, the screens
with screenshots and the older addresses that redirect here are in [The unified app](unified-app.md).

| Who | Address | Sign in with | Lands on |
|---|---|---|---|
| Visitor | http://localhost:5173/ | nothing: chat and read the privacy notice | Patient Chat |
| Patient | http://localhost:5173/#/sign-in/patient | a demo patient phone, then the SMS code ([section 6](#6-patient-sign-in-code-and-the-local-chat)) | Dashboard |
| Staff | http://localhost:5173/#/sign-in/staff | the staff login above plus its authenticator code | Dashboard |
| Admin | http://localhost:5173/#/sign-in/staff | the admin login above plus its authenticator code | Dashboard |

Staff and admins share one form; the role the server returns chooses the menu. To change role, sign out
first. A reload also signs out, because the session is kept in memory only.

Careful with the "Delete my data" page: it really runs the deletion on the demo patient you sign in
as. Re-run `python -m seed.dev_users` to bring the demo patients back.

What each admin page does, and its limits, are in [Admin configuration](admin-config.md).

## 6. Patient sign-in code and the local chat

The fake SMS provider keeps messages in the memory of the backend process. On a local server with
the fake provider, and nowhere else, read the latest message sent to a phone:

```bash
curl -s -X POST localhost:8000/__dev/last-sms -H 'content-type: application/json' \
  -d '{"to": "+910000007001"}'          # {"to": ..., "body": ..., "code": "123456"}
```

Request the code in the chat page (or `POST /auth/otp/request`), then read it here and type it
in. The route exists only when `ENVIRONMENT=local` and `SMS_PROVIDER=fake`; in every other setting it
is not registered, and a request gets 404. It never logs a message body, and it takes the phone in a POST body so the number is not in the access log.

The chat answers on a normal start only if a model is wired. For a local run without a key, set
`ASSISTANT_MODE=local-scripted` (restart the backend). That mode is a fixed script, not an AI model:
every reply says "Local scripted mode", it books the first open time when a signed-in patient says
"book an appointment", it answers everything else with a one-line hint, and the urgent
pre-screen still runs on every message (with a keyword check instead of a model). The backend
refuses to start with it outside `ENVIRONMENT=local`. With no mode set, `/assistant/turn` returns 503
`assistant_unavailable`, as designed. The Confirm button still books, and typed words never do.

## 7. Chat with the real model

Optional. This sends what you type in the chat to NVIDIA's hosted endpoint, using the model named in
plan D56. **Use invented text only. Patient text must not be sent until NVIDIA's terms are
approved** (plan D55, D56). Until then the mode is local only: the backend refuses it outside
`ENVIRONMENT=local`, and lifting that needs the owner's approval.

1. Get your own key from build.nvidia.com.
2. Set it in the shell that will run the backend. Typed this way it stays out of the shell history:

   ```bash
   read -rs NVIDIA_API_KEY && export NVIDIA_API_KEY      # paste the key, then press Enter
   ```

   Never put the key in `.env` or any other file in the repository. The backend does not read it
   from there.
3. In the same shell, choose the mode and restart the backend:

   ```bash
   export ASSISTANT_MODE=nvidia
   uvicorn app.main:app_factory --factory --reload
   ```

Without a usable key the backend refuses to start and says that `NVIDIA_API_KEY` is needed. The key
is never logged, stored or returned. Only the server needs it: the worker, migrations, seeding and
account recovery run without it. To go back, run `unset ASSISTANT_MODE NVIDIA_API_KEY` and
restart. Docker Compose does not pass these two variables on, so run the backend as shown here.

What to expect from the free endpoint:

- **It is slow.** One model call took about 24 seconds when it was measured, and a chat message can
  need several. Handing a message to a specialist agent added about 26 seconds at the median and 64
  seconds at the 95th percentile, compared with a single agent (see [Agents](agents.md)).
- **Slow calls are cut off.** One model call may take 30 seconds, and a specialist agent starts no new
  call once its calls add up to more than 30 seconds. If the orchestrator's call times out, or any
  chat call fails for another reason, the chat says the assistant is not available and gives the
  clinic phone. If a specialist runs out of time, the chat can offer to try again or to pass you to
  staff, and two specialist failures in a row hand the chat to staff.
- **Booking mostly does not finish.** Direct answers and short FAQ replies work. Booking needs several
  calls, so it mostly runs out of time and may hand the chat to staff. To try booking, use
  `ASSISTANT_MODE=local-scripted` (section 6), which books reliably.
- **The urgent check often runs out of time.** It has 2 seconds (plan D50), so expect emergency
  guidance on ordinary messages. After three failures in a row it is not asked for 60 seconds. This
  is the safe behaviour; urgent keywords are still caught without the model.
- **It takes about 40 requests a minute.** The urgent check counts, and a chat message uses several.
  Over the limit, the chat gives the clinic phone; try again a minute later.
- **Free credits run out.** Then every answer is the clinic phone message.

### Why a model call failed

When the chat gives the clinic phone or shows emergency guidance on an ordinary message, look in the
terminal where `uvicorn` runs. Each failed model call prints one line there:

```
model_call_failed caller=orchestrator failure=timeout elapsed_s=30.0
```

`caller` is the agent that asked (`orchestrator`, `booking`, `reschedule`, `cancellation` or `faq`),
or `classifier` for the urgent check. `elapsed_s` is how long the call took, in seconds. The line
never holds the message, the key or the provider's own error text. `failure` is one of:

| `failure` | What it means | What to do |
|---|---|---|
| `timeout` | The model did not answer in time (30 seconds for an agent, 2 for the urgent check) | Expected on the free endpoint; try again |
| `connection_error` | The backend could not reach NVIDIA | Check the internet connection, proxy or firewall |
| `http_401` or `http_403` | NVIDIA refused the key | Set a valid key in the shell and restart |
| `http_402` | The free credits are used up | See your account on build.nvidia.com |
| `http_404` or `http_410` | NVIDIA does not serve the model name | Report it: the name is `DEFAULT_NVIDIA_MODEL` in `assistant/assistant/nvidia.py` |
| `http_429` | Too many requests | Wait a minute |
| `http_500` and above | A problem on NVIDIA's side | Try again later |
| `ModelCallFailed` | The reply ran out of output space before it gave any text or tool call | Ask again, with a shorter message; report the line if it repeats |
| Any other name, such as `JSONDecodeError` | The reply could not be used, or the request was refused before it was sent | Report the line |

After three urgent-check failures in a row the check is not asked for 60 seconds, so emergency guidance
can appear with no new line. The same happens if the model answers the urgent check without a clear yes
or no.

## 8. Chat with a free model through OpenRouter

Optional, for testing the chat with a real model when NVIDIA's free endpoint is too slow. It is not
the production model (plan D56) and it is not part of the launch gates.

**Use invented text only, never patient text.** What you type goes to OpenRouter and to the company
that hosts the model. Hosts of free models may log it and use it: the page of the default model says
that use is logged.

The mode is **local only** (the backend refuses it outside `ENVIRONMENT=local`) and **free models
only** (the backend refuses to start with a model id that does not end in `:free`).

1. Make your own account and API key on openrouter.ai. You do not need to buy credits, and without
   credits there is nothing to spend. Leave paid extras such as web search off in the account.
2. Set the key in the shell that will run the backend. Typed this way it stays out of the shell
   history:

   ```bash
   read -rs OPENROUTER_API_KEY && export OPENROUTER_API_KEY      # paste the key, then press Enter
   ```

   Never put the key in `.env` or any other file in the repository. The backend does not read it
   from there.
3. In the same shell, choose the mode and restart the backend:

   ```bash
   export ASSISTANT_MODE=openrouter
   uvicorn app.main:app_factory --factory --reload
   ```

Without a usable key the backend refuses to start and says that `OPENROUTER_API_KEY` is needed. The
key is never logged, stored or returned. To go back, run
`unset ASSISTANT_MODE OPENROUTER_API_KEY OPENROUTER_MODEL` and restart. Docker Compose does not pass
these variables on, so run the backend as shown here.

The default model is `nvidia/nemotron-3.5-lightning:free`. To try another, set `OPENROUTER_MODEL`
before you start the backend. Pick one whose id ends in `:free` and whose page on openrouter.ai says
that it accepts `tools` and `tool_choice`; the agents cannot work without tool calling.

What to expect:

- **Free models may be slow or busy.** The time limits are the same as in section 7: 30 seconds for
  a model call and 2 seconds for the urgent check. A slow or failed urgent check shows emergency
  guidance on an ordinary message, which is the safe behaviour.
- **The model's thinking is switched off.** This mode asks the free model not to reason before it
  answers, so its output limit of 2,048 tokens goes to the answer itself. If a reply still runs out
  of that limit with no text and no tool call, the call counts as failed: the chat gives the clinic
  phone, and the terminal prints `model_call_failed ... failure=ModelCallFailed`.
- **There is a request limit.** OpenRouter's documentation gives free models 20 requests a minute and
  50 a day (1,000 a day for an account that has bought at least 10 credits). Failed requests count,
  the urgent check counts, and a chat message uses several. Over the limit, the chat gives the clinic
  phone.
- **Free models come and go.** If the default is withdrawn, choose another with `OPENROUTER_MODEL`.

A failed model call prints the same line as in
[Why a model call failed](#why-a-model-call-failed), with OpenRouter in place of NVIDIA. Three causes
differ: `http_402` means that the account's balance is below zero, `http_404` means that the model id
in `OPENROUTER_MODEL` is wrong or no longer served, and `http_429` means that the limit for the
minute or the day is used up, or that the model is busy.

## 9. Chat with a model on your computer

Optional. [Ollama](https://ollama.com) runs a free model on your own computer: no key, no account,
no request limit, and what you type stays on the computer. It is not the production model (plan D56)
and it is not part of the launch gates. Use invented text only, as everywhere in this guide.

The mode is **local only** (the backend refuses it outside `ENVIRONMENT=local`). Ollama's "cloud"
models run on Ollama's servers, so the backend refuses to start with one.

### Set up, once

1. Install Ollama. On Linux:

   ```bash
   curl -fsSL https://ollama.com/install.sh | sh
   ```

   On Windows or macOS, use the installer from ollama.com/download.
2. **Give the model a longer context.** By default Ollama keeps only about 4,000 tokens on most
   computers and silently drops the rest, which can cut off the agents' instructions and tools. Set
   16,384:

   - Linux (the installer runs Ollama as a service): `sudo systemctl edit ollama.service`, add the
     two lines below, save, then `sudo systemctl restart ollama`.

     ```ini
     [Service]
     Environment="OLLAMA_CONTEXT_LENGTH=16384"
     ```

   - Windows or macOS app: move the context length slider in Ollama's settings to 16k.
   - If you start Ollama yourself: `OLLAMA_CONTEXT_LENGTH=16384 ollama serve`.
3. Download the default model (about 3 GB; it uses about 4 GB of memory while loaded):

   ```bash
   ollama pull qwen3.5:4b
   ```

### Switch the chat to it

Add these lines to `backend/.env` (or `export` them in the shell that runs the backend), then
restart the backend:

```
ASSISTANT_MODE=ollama
OLLAMA_MODEL=qwen3.5:4b            # optional: this is the default
```

To switch back, remove or change the `ASSISTANT_MODE` line (and `unset ASSISTANT_MODE OLLAMA_MODEL`
if you exported them) and restart. A variable set in the shell wins over `.env`. Docker Compose does
not pass these variables on, and `localhost` inside a container is not your computer, so run the
backend as shown here.

To try another model, `ollama pull` it and set `OLLAMA_MODEL` to its name. Its page on ollama.com
must list `tools`; the agents cannot work without tool calling. `ollama ps` shows the loaded model,
its context length and whether it runs on the GPU or the CPU.

### What to expect

On a laptop with no supported GPU (Intel Core Ultra 7 255H, 16 GB of memory), with the default model:

- **A simple question took 35 to 50 seconds.** The model reads each prompt on the CPU, and a call to
  an agent may take up to 3 minutes before it is cut off (longer than in sections 7 and 8).
- **Booking did not finish.** A specialist agent starts no new call once its calls add up to more
  than 30 seconds, so after about 110 seconds the chat said it could not check, and two such failures
  in a row hand the chat to staff. To try booking on such a computer, use
  `ASSISTANT_MODE=local-scripted` (section 6).
- **Expect emergency guidance on ordinary messages.** The urgent check has 2 seconds (plan D50) and
  the model did not answer in time. This is the safe behaviour; urgent keywords are still caught
  without the model.
- **A smaller model was not better.** `qwen3.5:2b` was no faster in a chat and gave wrong opening
  hours.

A computer with a GPU that Ollama supports should be much faster; that was not measured.

A failed model call prints the same line as in
[Why a model call failed](#why-a-model-call-failed). `connection_error` means that Ollama is not
running, `http_404` that the model in `OLLAMA_MODEL` has not been pulled, and `timeout` that a call
took longer than this mode's limit of 3 minutes (2 seconds for the urgent check).

## 10. Tests

```bash
# backend: real PostgreSQL and Redis (the suite recreates the test database schema)
cd backend && pytest && ruff check . && ruff format --check .

# assistant: no database, no key, no network
cd assistant && pip install -e '.[dev]' && pytest && ruff check . && ruff format --check .

# browser check: thin Playwright (includes an axe accessibility scan and a keyboard-only walk), backend stubbed or run by the test (backend/e2e_server.py)
cd frontend && npx playwright install chromium && npm run test:e2e
```

The backend load test (fake model and SMS, scratch database) is in `docs/load-test.md`.

The image check CI runs, locally: from the repository root,
`docker build -f backend/Dockerfile -t clinic-backend .`, then run it with `DATABASE_URL`,
`REDIS_URL` and `ENVIRONMENT=local` set and call `/health`.

## What is still missing or limited

- The Celery worker has its own in-memory fake SMS provider. A message the worker sends (such as a
  reminder) cannot be read with `/__dev/last-sms`, which reads the backend process only. Login
  codes are sent by the backend, so those work.
- The fake SMS memory is cleared when the backend restarts (`--reload` restarts it on a code change).
- Local scripted mode books only the first open time of the first doctor in the demo data. For real
  answers, see [Chat with the real model](#7-chat-with-the-real-model),
  [Chat with a free model through OpenRouter](#8-chat-with-a-free-model-through-openrouter) or
  [Chat with a model on your computer](#9-chat-with-a-model-on-your-computer).
