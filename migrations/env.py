from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.engine import URL

from homenet.store import db_path

path = db_path()
path.parent.mkdir(parents=True, exist_ok=True)
engine = create_engine(URL.create("sqlite", database=str(path)))
with engine.connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
