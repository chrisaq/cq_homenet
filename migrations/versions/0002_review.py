from alembic import op

revision = "0002_review"
down_revision = "0001_inventory"


def upgrade():
    op.execute("""CREATE TABLE proposals (
        id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL,
        status TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
        fingerprint TEXT NOT NULL, body TEXT NOT NULL, journal TEXT,
        resolved_at TEXT, resolved_by TEXT, undo_of TEXT REFERENCES proposals(id)
    )""")
    op.execute("CREATE INDEX proposals_queue ON proposals(status,source,created_at)")
    op.execute("""CREATE TABLE capture_runs (
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, captured_at TEXT NOT NULL,
        received_at TEXT NOT NULL, status TEXT NOT NULL, detail TEXT, coverage TEXT
    )""")
    op.execute("CREATE INDEX capture_runs_source ON capture_runs(source,id)")
    op.execute("""CREATE TABLE capture_watermarks (
        source TEXT PRIMARY KEY, captured_at TEXT NOT NULL, fingerprint TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE staging_tokens (
        digest TEXT PRIMARY KEY, label TEXT UNIQUE NOT NULL, sources TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE measurements (
        dataset TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(dataset,id)
    )""")


def downgrade():
    for table in ("measurements", "staging_tokens", "capture_watermarks", "capture_runs", "proposals"):
        op.drop_table(table)
