from alembic import op

revision = "0001_inventory"
down_revision = None

TABLES = {
    "records": """dataset TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL,
    name TEXT NOT NULL, payload TEXT NOT NULL, updated_at TEXT NOT NULL,
    PRIMARY KEY(dataset,id)""",
    "sources": """id TEXT PRIMARY KEY, status TEXT NOT NULL, attempted_at TEXT,
    collected_at TEXT, detail TEXT, interval_seconds INTEGER, coverage TEXT,
    origin TEXT NOT NULL DEFAULT 'collector'""",
    "sightings": """id TEXT PRIMARY KEY, scope TEXT NOT NULL, mac TEXT NOT NULL,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, payload TEXT NOT NULL""",
    "audit": """id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL,
    action TEXT NOT NULL, subject TEXT NOT NULL, before TEXT, after TEXT""",
    "users": """username TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('admin','viewer')),
    password TEXT NOT NULL""",
    "sessions": """digest TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username),
    expires_at TEXT NOT NULL""",
    "tokens": """digest TEXT PRIMARY KEY, label TEXT UNIQUE NOT NULL, created_at TEXT NOT NULL""",
    "imports": "dataset TEXT PRIMARY KEY, id TEXT NOT NULL, applied_at TEXT NOT NULL",
}


def upgrade():
    for name, columns in TABLES.items():
        op.execute(f"CREATE TABLE {name} ({columns})")
    op.execute("CREATE INDEX records_kind ON records(kind, name, id)")
    op.execute("CREATE INDEX sightings_mac ON sightings(scope, mac)")


def downgrade():
    for name in reversed(TABLES):
        op.drop_table(name)
