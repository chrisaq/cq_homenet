from alembic import op

revision = "0006_push_plans"
down_revision = "0005_placement_attrs"


def upgrade():
    op.execute("""CREATE TABLE push_plans (
        id TEXT PRIMARY KEY,
        target_kind TEXT NOT NULL,
        target_id TEXT NOT NULL,
        action TEXT NOT NULL,
        status TEXT NOT NULL,
        actor TEXT NOT NULL,
        created_at TEXT NOT NULL,
        applied_at TEXT,
        fingerprint TEXT NOT NULL,
        desired_json TEXT NOT NULL,
        before_json TEXT NOT NULL,
        after_json TEXT,
        diff_json TEXT NOT NULL,
        warnings_json TEXT NOT NULL,
        error TEXT
    )""")
    op.execute("CREATE INDEX push_plans_created ON push_plans(created_at DESC)")
    op.execute("CREATE INDEX push_plans_target ON push_plans(target_kind, target_id)")


def downgrade():
    op.drop_table("push_plans")
