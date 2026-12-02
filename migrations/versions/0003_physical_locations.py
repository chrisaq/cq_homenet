from alembic import op

revision = "0003_physical_locations"
down_revision = "0002_review"


def upgrade():
    op.execute("""CREATE TABLE physical_locations (
        record_id TEXT PRIMARY KEY, location_id TEXT NOT NULL
    )""")
    op.execute("""INSERT INTO physical_locations
        SELECT item.id, json_extract(item.payload, '$.refs.location')
        FROM records item
        WHERE item.dataset='local' AND item.kind IN ('host','device','panel','port','jack')
          AND EXISTS (
            SELECT 1 FROM records loc WHERE loc.kind='location'
              AND loc.id=json_extract(item.payload, '$.refs.location')
          )
    """)


def downgrade():
    op.execute("""UPDATE records SET payload=json_set(payload, '$.refs.location',
        (SELECT location_id FROM physical_locations WHERE record_id=records.id))
        WHERE dataset='local' AND id IN (SELECT record_id FROM physical_locations)
    """)
    op.drop_table("physical_locations")
