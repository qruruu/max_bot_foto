"""Recognize printed coordinates on existing and future appeal photos."""
import sqlalchemy as sa

from alembic import op

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("stamp_latitude", "stamp_longitude"):
        op.add_column("appeal_photos", sa.Column(name, sa.Float()))
    op.add_column("appeal_photos", sa.Column("stamp_due_at", sa.DateTime(timezone=True), server_default=sa.func.now()))
    op.create_index("ix_appeal_stamp_due", "appeal_photos", ["stamp_due_at", "id"],
                    postgresql_where=sa.text("stamp_due_at IS NOT NULL"))


def downgrade():
    op.drop_index("ix_appeal_stamp_due", table_name="appeal_photos")
    for name in ("stamp_due_at", "stamp_longitude", "stamp_latitude"):
        op.drop_column("appeal_photos", name)
