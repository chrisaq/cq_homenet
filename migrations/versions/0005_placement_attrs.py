from alembic import op

revision = "0005_placement_attrs"
down_revision = "0004_floorplan"


def upgrade():
    op.execute("ALTER TABLE device_placements ADD COLUMN attrs TEXT NOT NULL DEFAULT '{}'")


def downgrade():
    pass
