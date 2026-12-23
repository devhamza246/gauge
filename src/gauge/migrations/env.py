"""Alembic entry point. The connection always comes from `gauge.migrations.upgrade`."""
from alembic import context

from gauge.store import Base

context.configure(connection=context.config.attributes["connection"], target_metadata=Base.metadata)
with context.begin_transaction():
    context.run_migrations()
