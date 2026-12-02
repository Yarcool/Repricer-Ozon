from __future__ import annotations

import os

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import Settings
from app.db.models import Base

config = context.config
url = os.environ.get("ALEMBIC_DATABASE_URL") or Settings.model_fields["database_url"].default
if os.environ.get("DATABASE_URL"):
    url = Settings._normalize_db_url(os.environ["DATABASE_URL"])
config.set_main_option("sqlalchemy.url", url)
target_metadata = Base.metadata


def run_offline() -> None:
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    eng = engine_from_config(
        config.get_section(config.config_ini_section), prefix="sqlalchemy.", poolclass=pool.NullPool
    )
    with eng.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()


run_offline() if context.is_offline_mode() else run_online()
