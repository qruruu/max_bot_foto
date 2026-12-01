"""Publish existing chat photos in appeal responses."""

import sqlalchemy as sa

from alembic import op

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("appeal_files", sa.Column("published_in_response", sa.Boolean(),
                                           nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("appeal_files", "published_in_response")
