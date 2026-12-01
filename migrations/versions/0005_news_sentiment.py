"""Persist article summaries and local sentiment results."""

import sqlalchemy as sa
from alembic import op

revision = "0005_news_sentiment"
down_revision = "0004_news_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("news_items", sa.Column("summary", sa.String(4000), nullable=True))
    op.add_column("news_items", sa.Column("sentiment_score", sa.Float(), nullable=True))
    op.add_column("news_items", sa.Column("sentiment_provenance", sa.String(200), nullable=True))


def downgrade() -> None:
    op.drop_column("news_items", "sentiment_provenance")
    op.drop_column("news_items", "sentiment_score")
    op.drop_column("news_items", "summary")
