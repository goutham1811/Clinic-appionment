# Deployment and data protection

Plan section 13 (deployment) and section 12 (encrypt data in transit and at rest). This page
records how the foundation meets the encryption requirements. Provider-specific names change,
so check the setting names below against your provider's current documentation when you set
up each environment.

## Environments

| Environment | Database and Redis | Encryption |
|---|---|---|
| local, test | `docker-compose.yml` or CI service containers, throwaway passwords | None. Never holds real data. |
| staging, production | Managed PostgreSQL and managed Redis in one India-region provider | Required, and enforced by the app (see below). |

## Encryption in transit (TLS)

The app refuses to start in `staging` or `production` unless:

- `DATABASE_SSLMODE` is `verify-full` (or `verify-ca`). `require` is not enough: it encrypts the
  connection but does not check who is on the other end. Set `DATABASE_SSLROOTCERT` to the
  provider's CA bundle so the server certificate can be verified.
- `REDIS_URL` starts with `rediss://` (TLS).

This is checked in `app/config.py` and tested in `backend/tests/test_config.py`. The database
engine passes the TLS settings to the driver in `app/db.py`. Celery uses the same `REDIS_URL`.

Also turn the matching switch on at the server, so a client that forgets cannot connect in
plain text:

| Service | Setting |
|---|---|
| PostgreSQL (AWS RDS) | parameter group `rds.force_ssl = 1` |
| PostgreSQL (Azure) | server parameter `require_secure_transport = ON`, minimum TLS 1.2 |
| PostgreSQL (GCP Cloud SQL) | `ssl_mode = ENCRYPTED_ONLY` (or stricter) |
| Redis | in-transit encryption enabled (ElastiCache `TransitEncryptionEnabled`, Azure Cache TLS port only, Memorystore in-transit encryption) |

Public traffic to the API and the static web apps is HTTPS only, terminated at the load
balancer or CDN. The client IP is read only from the trusted proxy hop (D48).

To confirm a live connection is encrypted, run `SELECT ssl, version FROM pg_stat_ssl WHERE pid =
pg_backend_pid();` from the app's database user. It must return `t`.

## Encryption at rest

Use the provider's managed encryption. Nothing in the app depends on a particular provider.

- **PostgreSQL:** storage encryption on, using a customer-managed key in the provider's key
  service (KMS or equivalent) where available, otherwise the provider-managed key. Enable it
  when the instance is created: most providers cannot turn it on later without a restore.
  Automated backups, point-in-time recovery logs and read replicas inherit the same key.
- **Redis:** at-rest encryption on where the provider offers it. Redis holds only disposable
  data (task state, rate limits, the Celery broker), never the only copy of anything.
- **Application-level:** the `users.mfa_secret` column holds a TOTP secret. The app encrypts it
  before it is stored, with `MFA_ENCRYPTION_KEY` from the environment (`app/auth/secret_box.py`).
  The column is not readable as plain text even with database access. Back the key up with the
  other secrets: losing it means every staff member enrols their authenticator again. See
  `docs/staff-auth.md`.
- **Secrets:** environment variables from the host's secret store. The repo holds only
  `.env.example`.

## Access to the database

Restrict database access to the backend and worker network only (private subnet or private
endpoint, no public address). Use separate database users for the app and for migrations.
No patient data is copied into staging, tests or fixtures; the seed data is invented.

## Setup checklist (per hosted environment)

1. Create PostgreSQL with storage encryption on and TLS enforced; note the CA bundle.
2. Create Redis with in-transit and at-rest encryption.
3. Set `ENVIRONMENT`, `DATABASE_URL`, `DATABASE_SSLMODE=verify-full`, `DATABASE_SSLROOTCERT`
   and `REDIS_URL` (`rediss://`) as secrets. Also set `SLOT_TOKEN_SECRET` (at least 32 random
   characters, for example `openssl rand -hex 32`): it signs slot tokens, and the app refuses to
   start in staging or production without it. `AUTH_SECRET` and `MFA_ENCRYPTION_KEY` (at least 32
   characters) are required the same way.
4. Run `alembic upgrade head`. It creates the schema and installs the default policies and
   retention rows (`app/defaults.py`), which every environment needs. Run `python -m seed.load`
   only in local and staging: production never gets the demo clinic.
   Waitlist retention: an expired waitlist entry is kept 30 days after its window ends, then removed (class `expired_waitlist_entry`, plan D58). No migration was added, so re-run the defaults install on any existing database: call `install_defaults(conn)` from `app.defaults` inside an `engine.begin()` block (idempotent; existing rows are left alone).
5. Check `/health` and the `pg_stat_ssl` query above.
