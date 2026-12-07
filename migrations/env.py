from pathlib import Path

from alembic import context
from sqlalchemy import URL, create_engine
from sqlalchemy.engine import make_url

from app.core.config import settings
from app.run_schema import metadata

if settings.database_url:
    url = make_url(settings.database_url)
    if url.drivername in ("postgres", "postgresql"):
        url = url.set(drivername="postgresql+psycopg")
else:
    path = Path(settings.run_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    url = URL.create("sqlite", database=str(path))
with create_engine(url).begin() as connection:
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()
