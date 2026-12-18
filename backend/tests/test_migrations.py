from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tests.conftest import BACKEND_DIR

SCRATCH_DB = "clinic_migration_check"


def test_migrations_run_from_an_empty_database_and_back(settings):
    """Upgrade, downgrade and upgrade again on a scratch database; defaults come with 0001."""
    url = make_url(settings.database_url)
    scratch_url = url.set(database=SCRATCH_DB)
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS {SCRATCH_DB} WITH (FORCE)"))
        conn.execute(text(f"CREATE DATABASE {SCRATCH_DB}"))
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option(
        "sqlalchemy.url", scratch_url.render_as_string(hide_password=False).replace("%", "%%")
    )
    scratch = create_engine(scratch_url)
    try:
        command.upgrade(cfg, "head")
        with scratch.connect() as conn:
            retention = conn.execute(text("SELECT count(*) FROM retention")).scalar_one()
            policies = conn.execute(text("SELECT count(*) FROM policies")).scalar_one()
            branches = conn.execute(text("SELECT count(*) FROM branches")).scalar_one()
        # Defaults ship with the schema; the demo clinic does not.
        assert (retention, policies, branches) == (10, 7, 0)

        command.downgrade(cfg, "base")
        with scratch.connect() as conn:
            left = conn.execute(
                text(
                    "SELECT count(*) FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
                )
            ).scalar_one()
        assert left == 0

        command.upgrade(cfg, "head")
    finally:
        scratch.dispose()
        with admin.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {SCRATCH_DB} WITH (FORCE)"))
        admin.dispose()
