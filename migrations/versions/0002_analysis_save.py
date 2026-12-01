"""Persist the FibDiv Save mode for queued analyses."""

import sqlalchemy as sa
from alembic import op

revision = "0002_analysis_save"
down_revision = "0001_stage1_mvp"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "analyses",
        sa.Column("save", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("analyses", "save")
