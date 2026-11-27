"""Base schema (plan section 6).

The default policies and retention rows are installed too (app/defaults.py), because every
environment needs them, not only the demo clinic.

Every timestamp is ``timestamptz`` (stored in UTC, shown in the branch timezone). There is no
pre-generated slots table: availability is computed on demand from ``working_hours``,
``time_off``, ``appointments`` and ``pending_actions``.

Revision ID: 0001
Revises:
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE shifts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE,
    start_time time NOT NULL,
    end_time time NOT NULL,
    crosses_midnight boolean NOT NULL DEFAULT false
);

CREATE TABLE branches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE,
    address text NOT NULL,
    phone text NOT NULL,
    emergency_contact text NOT NULL,
    timezone text NOT NULL DEFAULT 'Asia/Kolkata',
    staffed_hours jsonb NOT NULL DEFAULT '{}',
    active boolean NOT NULL DEFAULT true
);

-- No doctor role: doctors have no login in v1.
CREATE TABLE users (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    role text NOT NULL CHECK (role IN ('patient', 'staff', 'admin', 'privacy_officer')),
    branch_id bigint REFERENCES branches (id),
    name text,
    phone text,
    email text,
    password_hash text,
    mfa_secret text,  -- encrypted by the application before it is stored (auth slice)
    failed_logins integer NOT NULL DEFAULT 0,
    locked_until timestamptz,
    last_login_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (role <> 'staff' OR branch_id IS NOT NULL)  -- one branch per staff account
);
CREATE UNIQUE INDEX users_email_key ON users (lower(email)) WHERE email IS NOT NULL;

CREATE TABLE patient_accounts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL UNIQUE REFERENCES users (id),
    phone text UNIQUE,  -- unique per account; NULL for a staff-only walk-in profile
    verified boolean NOT NULL DEFAULT false,
    notification_channel text NOT NULL DEFAULT 'sms',
    consent_flags jsonb NOT NULL DEFAULT '{}',
    last_seen_at timestamptz,
    notice_email text
);

CREATE TABLE patient_profiles (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES patient_accounts (id),
    name text NOT NULL,
    relationship text NOT NULL CHECK (relationship IN ('self', 'child', 'spouse', 'other')),
    date_of_birth date,
    is_minor boolean NOT NULL DEFAULT false,
    guardian_consent_at timestamptz,
    preferred_branch_id bigint REFERENCES branches (id),
    -- A minor exists only as a dependent, with a recorded guardian consent.
    CHECK (NOT is_minor OR (guardian_consent_at IS NOT NULL AND relationship <> 'self'))
);
CREATE INDEX patient_profiles_account_idx ON patient_profiles (account_id);

CREATE TABLE specialties (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE
);

CREATE TABLE doctors (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    branch_id bigint NOT NULL REFERENCES branches (id),
    specialty_id bigint NOT NULL REFERENCES specialties (id),
    shift_id bigint NOT NULL REFERENCES shifts (id),
    display_name text NOT NULL,
    bio text,
    active boolean NOT NULL DEFAULT true
);
CREATE INDEX doctors_branch_specialty_idx ON doctors (branch_id, specialty_id);

CREATE TABLE services (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    specialty_id bigint NOT NULL REFERENCES specialties (id),
    appointment_type text NOT NULL,
    duration_min integer NOT NULL CHECK (duration_min > 0),
    buffer_min integer NOT NULL DEFAULT 0 CHECK (buffer_min >= 0),
    price numeric(10, 2) NOT NULL CHECK (price >= 0),  -- INR, no tax logic
    prep_instructions text,
    active boolean NOT NULL DEFAULT true
);

CREATE TABLE doctor_services (
    doctor_id bigint NOT NULL REFERENCES doctors (id),
    service_id bigint NOT NULL REFERENCES services (id),
    price_override numeric(10, 2) CHECK (price_override >= 0),
    PRIMARY KEY (doctor_id, service_id)
);

-- Weekly pattern. A weekday with no row is a day off. Times are local to the branch and
-- end_time < start_time means the shift crosses midnight.
CREATE TABLE working_hours (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doctor_id bigint NOT NULL REFERENCES doctors (id),
    weekday smallint NOT NULL CHECK (weekday BETWEEN 0 AND 6),  -- 0 = Monday
    start_time time NOT NULL,
    end_time time NOT NULL,
    UNIQUE (doctor_id, weekday)
);

CREATE TABLE time_off (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doctor_id bigint NOT NULL REFERENCES doctors (id),
    start_at timestamptz NOT NULL,
    end_at timestamptz NOT NULL,
    reason text,
    CHECK (end_at > start_at)
);
CREATE INDEX time_off_doctor_idx ON time_off (doctor_id, start_at);

CREATE TABLE appointments (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES patient_accounts (id),
    profile_id bigint NOT NULL REFERENCES patient_profiles (id),
    branch_id bigint NOT NULL REFERENCES branches (id),
    doctor_id bigint NOT NULL REFERENCES doctors (id),
    service_id bigint NOT NULL REFERENCES services (id),
    start_at timestamptz NOT NULL,
    end_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'confirmed'
        CHECK (status IN ('confirmed', 'cancelled', 'completed', 'no_show')),
    created_via text NOT NULL CHECK (created_via IN ('assistant', 'portal')),
    CHECK (end_at > start_at),
    -- Final authority against double-booking.
    CONSTRAINT appointments_no_overlap EXCLUDE USING gist (
        doctor_id WITH =, tstzrange(start_at, end_at) WITH &&
    ) WHERE (status <> 'cancelled')
);
CREATE INDEX appointments_account_idx ON appointments (account_id);
CREATE INDEX appointments_start_idx ON appointments (start_at);

CREATE TABLE waitlist (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES patient_accounts (id),
    profile_id bigint NOT NULL REFERENCES patient_profiles (id),
    service_id bigint NOT NULL REFERENCES services (id),
    doctor_id bigint REFERENCES doctors (id),
    window_start timestamptz NOT NULL,
    window_end timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'waiting'
);

CREATE TABLE policies (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    key text NOT NULL UNIQUE,
    title text NOT NULL,
    body text,
    value jsonb,  -- typed value (number, boolean, ...)
    version integer NOT NULL DEFAULT 1,
    updated_by bigint REFERENCES users (id)
);

-- Drives the automatic deletion jobs. keep_days NULL means "not deleted by age".
CREATE TABLE retention (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    data_class text NOT NULL UNIQUE,
    keep_days integer CHECK (keep_days > 0)
);

CREATE TABLE handoffs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES patient_accounts (id),
    branch_id bigint NOT NULL REFERENCES branches (id),
    reason_code text NOT NULL,
    priority text NOT NULL DEFAULT 'normal' CHECK (priority IN ('normal', 'urgent')),
    source_agent text NOT NULL,
    summary text,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'claimed', 'closed')),
    assigned_to bigint REFERENCES users (id),
    opened_at timestamptz NOT NULL DEFAULT now(),
    first_response_at timestamptz,
    closed_at timestamptz,
    outcome text,
    created_at timestamptz NOT NULL DEFAULT now()
);
-- One open handoff per patient account.
CREATE UNIQUE INDEX handoffs_one_open_per_account ON handoffs (account_id)
    WHERE status <> 'closed';

CREATE TABLE memory_facts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES patient_accounts (id),
    key text NOT NULL,
    value text NOT NULL,
    category text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor text NOT NULL,
    action text NOT NULL,
    entity text NOT NULL,
    entity_id text,
    before jsonb,
    after jsonb,
    at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_log_at_idx ON audit_log (at);

CREATE TABLE notifications (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES patient_accounts (id),
    type text NOT NULL,
    channel text NOT NULL DEFAULT 'sms',
    status text NOT NULL,
    sent_at timestamptz
);

-- The single table for every pending write. Booking and reschedule reserve a time; cancel
-- reserves nothing.
CREATE TABLE pending_actions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES patient_accounts (id),
    profile_id bigint NOT NULL REFERENCES patient_profiles (id),
    type text NOT NULL CHECK (type IN ('booking', 'reschedule', 'cancel')),
    appointment_id bigint REFERENCES appointments (id) ON DELETE SET NULL,
    doctor_id bigint REFERENCES doctors (id),
    service_id bigint REFERENCES services (id),
    start_at timestamptz,
    end_at timestamptz,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'confirmed', 'discarded', 'expired')),
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (
        (type = 'cancel' AND start_at IS NULL AND end_at IS NULL)
        OR (type <> 'cancel' AND doctor_id IS NOT NULL AND start_at IS NOT NULL
            AND end_at IS NOT NULL AND end_at > start_at)
    ),
    -- No two live reservations overlap for one doctor.
    CONSTRAINT pending_actions_no_overlap EXCLUDE USING gist (
        doctor_id WITH =, tstzrange(start_at, end_at) WITH &&
    ) WHERE (status = 'pending' AND start_at IS NOT NULL)
);
-- One pending action per patient account, across devices.
CREATE UNIQUE INDEX pending_actions_one_per_account ON pending_actions (account_id)
    WHERE status = 'pending';

-- Metadata only. Never message bodies.
CREATE TABLE agent_runs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_hash text NOT NULL,
    agent text NOT NULL,
    tool_call_count integer NOT NULL DEFAULT 0,
    status text NOT NULL,
    latency_ms integer,
    tokens_in integer,
    tokens_out integer,
    created_at timestamptz NOT NULL DEFAULT now()
);
"""


def upgrade() -> None:
    op.execute(SCHEMA)
    from app.defaults import install_defaults

    install_defaults(op.get_bind())


TABLES = [
    "agent_runs", "pending_actions", "notifications", "audit_log", "memory_facts", "handoffs",
    "retention", "policies", "waitlist", "appointments", "time_off", "working_hours",
    "doctor_services", "services", "doctors", "specialties", "patient_profiles",
    "patient_accounts", "users", "branches", "shifts",
]  # fmt: skip


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE {table}")
