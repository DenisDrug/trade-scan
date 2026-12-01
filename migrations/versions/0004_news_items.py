"""Persistent normalized news cache."""

import sqlalchemy as sa
from alembic import op

revision = "0004_news_items"
down_revision = "0003_analysis_strategy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "news_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("item_id", sa.String(64), nullable=False),
        sa.Column("source", sa.String(100), nullable=False),
        sa.Column("title", sa.String(1000), nullable=False),
        sa.Column("url", sa.String(2000), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("impact", sa.String(10), nullable=True),
        sa.Column("bias", sa.String(10), nullable=True),
        sa.Column("provenance", sa.String(200), nullable=True),
        sa.UniqueConstraint("item_id", name="uq_news_items_item_id"),
    )
    op.create_index("ix_news_items_source_published_at", "news_items", ["source", "published_at"])


def downgrade() -> None:
    op.drop_index("ix_news_items_source_published_at", table_name="news_items")
    op.drop_table("news_items")
