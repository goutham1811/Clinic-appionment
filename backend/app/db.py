from sqlalchemy import Engine, create_engine

from app.config import Settings


def connect_args(settings: Settings) -> dict[str, str]:
    """Every session is pinned to UTC; TLS settings pass straight through to libpq."""
    args = {"options": "-c timezone=UTC"}
    if settings.database_sslmode:
        args["sslmode"] = settings.database_sslmode
    if settings.database_sslrootcert:
        args["sslrootcert"] = settings.database_sslrootcert
    return args


def make_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url, connect_args=connect_args(settings), pool_pre_ping=True
    )
