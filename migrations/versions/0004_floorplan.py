from alembic import op

revision = "0004_floorplan"
down_revision = "0003_physical_locations"


def upgrade():
    op.execute("""CREATE TABLE floorplans (
        id TEXT PRIMARY KEY,
        version INTEGER NOT NULL,
        payload TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        updated_by TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE device_placements (
        record_id TEXT PRIMARY KEY,
        level_id TEXT NOT NULL,
        x_m REAL NOT NULL,
        y_m REAL NOT NULL,
        z_m REAL,
        mount TEXT,
        location_path TEXT NOT NULL,
        location_segments TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    op.execute("CREATE INDEX device_placements_level ON device_placements(level_id)")
    op.execute("CREATE INDEX device_placements_path ON device_placements(location_path)")


def downgrade():
    op.drop_table("device_placements")
    op.drop_table("floorplans")
