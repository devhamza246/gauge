"""Database upgrades. `Store` runs them when it opens a database, so there is no separate command to run.

To change the schema: edit the models in store.py and add the next numbered file in versions/. Keep changes additive
(new nullable columns), so the previous image still works on the upgraded database if a deploy is rolled back."""
from __future__ import annotations

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, inspect, text

LOCK_ID = 4283465  # any constant: services that start together take turns


def _upgrade(connection: Connection, config: Config, script: ScriptDirectory) -> None:
    current = MigrationContext.configure(connection).get_current_revision()
    known = {revision.revision for revision in script.walk_revisions()}
    if current == script.get_current_head() or (current and current not in known):
        return  # up to date, or upgraded by a newer version before a rollback
    config.attributes["connection"] = connection
    if current is None and inspect(connection).has_table("runs"):
        command.stamp(config, "0001")  # made before migrations existed; the tables are those of 0001
    command.upgrade(config, "head")


def upgrade(engine: Engine) -> None:
    """Bring the database to the current schema, creating it if it is empty."""
    config = Config()
    config.set_main_option("script_location", "gauge:migrations")
    script = ScriptDirectory.from_config(config)
    with engine.connect() as connection:
        if MigrationContext.configure(connection).get_current_revision() == script.get_current_head():
            return
    with engine.begin() as connection:
        if engine.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": LOCK_ID})
        _upgrade(connection, config, script)
