"""add venues.r365_location_ref

Revision ID: 3f7d9c2e8b41
Revises: 9ed3cc71694b
Create Date: 2026-12-28

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "3f7d9c2e8b41"
down_revision = "9ed3cc71694b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Unique index rather than a constraint: SQLite (local test DB) cannot
    # ALTER-add constraints, and the index serves the same uniqueness.
    op.add_column(
        "venues",
        sa.Column("r365_location_ref", sa.String(length=120), nullable=True),
    )
    op.create_index(
        "ix_venues_r365_location_ref", "venues", ["r365_location_ref"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ix_venues_r365_location_ref", table_name="venues")
    op.drop_column("venues", "r365_location_ref")
