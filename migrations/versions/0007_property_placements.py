from alembic import op

revision = "0007_property_placements"
down_revision = "0006_push_plans"


def upgrade():
    op.execute("ALTER TABLE floorplans ADD COLUMN property_id TEXT")
    op.execute("ALTER TABLE floorplans ADD COLUMN sync_info TEXT")
    op.execute("""CREATE TABLE parked_placements (
        property_id TEXT NOT NULL, record_id TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(property_id, record_id))""")


def downgrade():
    raise RuntimeError("Restore a pre-migration backup to avoid losing parked placements")
