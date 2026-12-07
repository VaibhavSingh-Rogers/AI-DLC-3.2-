"""Versioned relational journal schema shared by startup and Alembic."""
import json

from sqlalchemy import (JSON, Column, ForeignKey, Index, Integer, MetaData, String,
                        Table, inspect, select, text)

metadata = MetaData()
runs = Table("workflow_runs", metadata,
    Column("run_id", String(128), primary_key=True),
    Column("phase", String(32), index=True),
    Column("updated_at", String(40), nullable=False, default=""),
    Column("last_event_id", Integer, nullable=False, default=0),
    Column("pending_approval", JSON(none_as_null=True)),
    Column("attributes", JSON, nullable=False))
sections = Table("workflow_state", metadata,
    Column("run_id", ForeignKey("workflow_runs.run_id", ondelete="CASCADE"), primary_key=True),
    Column("name", String(128), primary_key=True),
    Column("value", JSON))
events = Table("workflow_events", metadata,
    Column("run_id", ForeignKey("workflow_runs.run_id", ondelete="CASCADE"), primary_key=True),
    Column("event_id", Integer, primary_key=True),
    Column("value", JSON, nullable=False))
chat = Table("workflow_chat", metadata,
    Column("run_id", ForeignKey("workflow_runs.run_id", ondelete="CASCADE"), primary_key=True),
    Column("sequence", Integer, primary_key=True),
    Column("value", JSON, nullable=False))
usage = Table("workflow_usage", metadata,
    Column("run_id", ForeignKey("workflow_runs.run_id", ondelete="CASCADE"), primary_key=True),
    Column("value", JSON, nullable=False))
engineer_profile = Table("engineer_profile", metadata,
    Column("profile_id", Integer, primary_key=True),
    Column("display_name", String(64), nullable=False),
    Column("updated_at", String(40), nullable=False))
migrations = Table("workflow_journal_migrations", metadata,
                   Column("revision", String(80), primary_key=True))
Index("ix_workflow_runs_recent", runs.c.updated_at.desc(), runs.c.run_id)


def split_item(item):
    journal_fields = {"phase", "pending_approval", "state", "events", "chat", "usage", "last_event_id"}
    return {key: value for key, value in item.items() if key not in journal_fields}


def upgrade(connection):
    metadata.create_all(connection)
    revision = "3100_legacy_runs"
    if connection.scalar(select(migrations.c.revision).where(migrations.c.revision == revision)):
        return
    if not inspect(connection).has_table("runs"):
        return
    # Preserve the legacy table for rollback and make importing it idempotent.
    legacy = connection.execute(text("SELECT run_id,payload FROM runs")).mappings()
    import_legacy(connection, legacy)
    connection.execute(migrations.insert().values(revision=revision))


def import_legacy(connection, legacy):
    imported = 0
    for row in legacy:
        run_id = row["run_id"]
        if connection.scalar(select(runs.c.run_id).where(runs.c.run_id == run_id)):
            continue
        item = json.loads(row["payload"])
        timeline = item.get("events", [])
        connection.execute(runs.insert().values(
            run_id=run_id, phase=item.get("phase"), pending_approval=item.get("pending_approval"),
            attributes=split_item(item), updated_at=timeline[-1].get("time", "") if timeline else "",
            last_event_id=max([item.get("last_event_id", 0), *[event["id"] for event in timeline]])))
        for key, value in item.get("state", {}).items():
            connection.execute(sections.insert().values(run_id=run_id, name=key, value=value))
        if timeline:
            connection.execute(events.insert(), [
                dict(run_id=run_id, event_id=event["id"], value=event) for event in timeline])
        if item.get("chat"):
            connection.execute(chat.insert(), [
                dict(run_id=run_id, sequence=index, value=entry)
                for index, entry in enumerate(item["chat"], 1)])
        if item.get("usage") is not None:
            connection.execute(usage.insert().values(run_id=run_id, value=item["usage"]))
        imported += 1
    return imported
