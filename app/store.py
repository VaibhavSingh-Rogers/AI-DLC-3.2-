"""Async interface over the pooled SQLite/PostgreSQL workflow journal."""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import URL, create_engine, event, func, select
from sqlalchemy.engine import make_url

from app.core.config import settings
from app.run_schema import chat, engineer_profile, events, runs, sections, split_item, upgrade, usage


class RunStore:
    def __init__(self, path=None):
        self.path = Path(path or settings.run_db_path)
        database_url = settings.database_url if path is None else ""
        if database_url:
            url = make_url(database_url)
            if url.drivername in ("postgres", "postgresql"):
                url = url.set(drivername="postgresql+psycopg")
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            url = URL.create("sqlite", database=str(self.path))
        self.engine = create_engine(url, pool_pre_ping=True,
                                    json_serializer=lambda value: json.dumps(value, default=str))
        if self.engine.dialect.name == "sqlite":
            @event.listens_for(self.engine, "connect")
            def configure(db, _):
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA busy_timeout=10000")
                db.execute("PRAGMA journal_mode=WAL")
        with self.engine.begin() as db:
            if db.dialect.name == "postgresql":
                from sqlalchemy import text
                db.execute(text("SELECT pg_advisory_xact_lock(317001)"))
            else:
                db.exec_driver_sql("BEGIN IMMEDIATE")
            upgrade(db)

    async def _transaction(self, work, *, write=False):
        def run():
            with self.engine.begin() as db:
                if write and db.dialect.name == "sqlite":
                    db.exec_driver_sql("BEGIN IMMEDIATE")
                return work(db)
        return await asyncio.to_thread(run)

    @staticmethod
    def _row(db, run_id, lock=False):
        query = select(runs).where(runs.c.run_id == run_id)
        if lock:
            query = query.with_for_update()
        return db.execute(query).mappings().first()

    def _read(self, db, run_id, detail=False, row=None):
        row = row if row is not None else self._row(db, run_id)
        if row is None:
            return None
        item = {**row["attributes"], "phase": row["phase"], "pending_approval": row["pending_approval"],
                "last_event_id": row["last_event_id"],
                "state": dict(db.execute(select(sections.c.name, sections.c.value)
                                         .where(sections.c.run_id == run_id)).all())}
        record = db.execute(select(usage.c.value).where(usage.c.run_id == run_id)).first()
        if record:
            item["usage"] = record[0]
        if detail:
            item["events"] = list(db.scalars(select(events.c.value).where(events.c.run_id == run_id)
                                             .order_by(events.c.event_id)))
            item["chat"] = list(db.scalars(select(chat.c.value).where(chat.c.run_id == run_id)
                                           .order_by(chat.c.sequence)))
        return item

    @staticmethod
    def _state(db, run_id, state):
        old = dict(db.execute(select(sections.c.name, sections.c.value)
                              .where(sections.c.run_id == run_id)).all())
        removed = old.keys() - state.keys()
        if removed:
            db.execute(sections.delete().where(sections.c.run_id == run_id, sections.c.name.in_(removed)))
        for name, value in state.items():
            match = (sections.c.run_id == run_id, sections.c.name == name)
            if name not in old:
                db.execute(sections.insert().values(run_id=run_id, name=name, value=value))
            elif old[name] != value:
                db.execute(sections.update().where(*match).values(value=value))

    async def list_runs(self, *, compact=False, limit=None, phase=None):
        def work(db):
            query = select(runs).order_by(runs.c.updated_at.desc(), runs.c.run_id)
            if phase:
                query = query.where(runs.c.phase == phase)
            if limit:
                query = query.limit(limit)
            rows = db.execute(query).mappings().all()
            if not compact or not rows:
                return [(row["run_id"], self._read(db, row["run_id"], detail=True, row=row)) for row in rows]
            result = {row["run_id"]: {"phase": row["phase"], "state": {}} for row in rows}
            for run_id, name, value in db.execute(select(sections).where(
                sections.c.run_id.in_(result), sections.c.name.in_(("jira_key", "repository", "branch"))
            )):
                result[run_id]["state"][name] = value
            for run_id, value in db.execute(select(usage).where(usage.c.run_id.in_(result))):
                result[run_id]["usage"] = value
            return list(result.items())
        return await self._transaction(work)

    async def put(self, run_id, value):
        def work(db):
            if self._row(db, run_id, lock=True) is not None:
                db.execute(runs.delete().where(runs.c.run_id == run_id))
            timeline = value.get("events", [])
            db.execute(runs.insert().values(run_id=run_id, phase=value.get("phase"),
                pending_approval=value.get("pending_approval"), attributes=split_item(value),
                updated_at=timeline[-1].get("time", "") if timeline else "",
                last_event_id=value.get("last_event_id", max((e["id"] for e in timeline), default=0))))
            self._state(db, run_id, value.get("state", {}))
            for table, sequence, records in ((events, "event_id", timeline), (chat, "sequence", value.get("chat", []))):
                if records:
                    db.execute(table.insert(), [{"run_id": run_id, sequence: entry["id"] if table is events else index,
                                                 "value": entry} for index, entry in enumerate(records, 1)])
            if value.get("usage") is not None:
                db.execute(usage.insert().values(run_id=run_id, value=value["usage"]))
        await self._transaction(work, write=True)

    async def get(self, run_id, *, detail=True):
        return await self._transaction(lambda db: self._read(db, run_id, detail))

    async def update(self, run_id, *, return_item=True, **changes):
        def work(db):
            row = self._row(db, run_id, lock=True)
            if row is None:
                return None
            columns = {key: changes[key] for key in ("phase", "pending_approval") if key in changes}
            attrs = split_item(changes)
            if attrs:
                columns["attributes"] = {**row["attributes"], **attrs}
            if columns:
                db.execute(runs.update().where(runs.c.run_id == run_id).values(**columns))
            if "state" in changes:
                self._state(db, run_id, changes["state"])
            return self._read(db, run_id) if return_item else None
        return await self._transaction(work, write=True)

    async def claim_approval(self, run_id, expected_type=None):
        def work(db):
            row = self._row(db, run_id, lock=True)
            if not row or row["phase"] != "awaiting_approval":
                return False
            if expected_type and (row["pending_approval"] or {}).get("type") != expected_type:
                return False
            db.execute(runs.update().where(runs.c.run_id == run_id)
                       .values(phase="running", pending_approval=None))
            return True
        return await self._transaction(work, write=True)

    async def events_after(self, run_id, after):
        def work(db):
            if self._row(db, run_id) is None:
                return None
            return list(db.scalars(select(events.c.value)
                .where(events.c.run_id == run_id, events.c.event_id > after).order_by(events.c.event_id)))
        return await self._transaction(work)

    async def add_event(self, run_id, entry):
        def work(db):
            row = self._row(db, run_id, lock=True)
            if row is None:
                return None
            event_id = row["last_event_id"] + 1
            result = {**entry, "id": event_id}
            db.execute(events.insert().values(run_id=run_id, event_id=event_id, value=result))
            db.execute(events.delete().where(events.c.run_id == run_id, events.c.event_id <= event_id - 3000))
            db.execute(runs.update().where(runs.c.run_id == run_id)
                       .values(last_event_id=event_id, updated_at=entry.get("time", row["updated_at"])))
            return result
        return await self._transaction(work, write=True)

    async def add_chat(self, run_id, role, content):
        def work(db):
            if self._row(db, run_id, lock=True) is None:
                return None
            number = (db.scalar(select(func.max(chat.c.sequence)).where(chat.c.run_id == run_id)) or 0) + 1
            entry = {"role": role, "content": content, "time": datetime.now(timezone.utc).isoformat()}
            db.execute(chat.insert().values(run_id=run_id, sequence=number, value=entry))
            db.execute(chat.delete().where(chat.c.run_id == run_id, chat.c.sequence <= number - 150))
            return entry
        return await self._transaction(work, write=True)

    async def add_usage(self, run_id, agent_name, entries):
        counter_names = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
                         "premium_requests", "ai_credits")
        def work(db):
            if self._row(db, run_id, lock=True) is None:
                return None
            record = db.execute(select(usage.c.value).where(usage.c.run_id == run_id)).first()
            totals = record[0] if record else {"totals": {}, "by_agent": {}, "by_model": {}}
            for entry in entries:
                for bucket in (totals["totals"], totals["by_agent"].setdefault(agent_name, {}),
                               totals["by_model"].setdefault(entry.get("model", "unknown"), {})):
                    bucket["calls"] = bucket.get("calls", 0) + 1
                    for key in counter_names:
                        if entry.get(key) is not None:
                            bucket[key] = bucket.get(key, 0) + entry[key]
            if record:
                db.execute(usage.update().where(usage.c.run_id == run_id).values(value=totals))
            else:
                db.execute(usage.insert().values(run_id=run_id, value=totals))
            return totals
        return await self._transaction(work, write=True)


    async def get_profile(self):
        def work(db):
            row = db.execute(select(engineer_profile.c.display_name, engineer_profile.c.updated_at)
                             .where(engineer_profile.c.profile_id == 1)).mappings().first()
            return dict(row) if row else {"display_name": "Engineer", "updated_at": None}
        return await self._transaction(work)

    async def save_profile(self, display_name):
        def work(db):
            if db.dialect.name == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
            else:
                from sqlalchemy.dialects.sqlite import insert
            values = {"display_name": display_name, "updated_at": datetime.now(timezone.utc).isoformat()}
            query = insert(engineer_profile).values(profile_id=1, **values)
            db.execute(query.on_conflict_do_update(index_elements=["profile_id"], set_=values))
            return values
        return await self._transaction(work, write=True)


store = RunStore()
