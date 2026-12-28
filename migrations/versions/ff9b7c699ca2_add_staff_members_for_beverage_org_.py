"""add staff_members for beverage org hierarchy

Revision ID: ff9b7c699ca2
Revises: a7c41d2e5b90
Create Date: 2026-12-28

Venue-scoped beverage staff and reporting lines (D5). `reports_to_id` is
nullable — a NULL means the person answers to nobody named yet, and the
org-tree views render such members as their own roots. Team data comes
only from Luke, so the table ships empty in production.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "ff9b7c699ca2"
down_revision: Union[str, None] = "a7c41d2e5b90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "staff_members",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("venue_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("position", sa.String(length=120), nullable=False),
        sa.Column("reports_to_id", sa.Uuid(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["reports_to_id"],
            ["staff_members.id"],
            name="fk_staff_members_reports_to_id_staff_members",
            ondelete="set null",
        ),
        sa.ForeignKeyConstraint(
            ["venue_id"],
            ["venues.id"],
            name="fk_staff_members_venue_id_venues",
            ondelete="cascade",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_staff_members"),
    )
    op.create_index(
        "ix_staff_members_reports_to_id", "staff_members", ["reports_to_id"], unique=False
    )
    op.create_index("ix_staff_members_venue_id", "staff_members", ["venue_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_staff_members_venue_id", table_name="staff_members")
    op.drop_index("ix_staff_members_reports_to_id", table_name="staff_members")
    op.drop_table("staff_members")
