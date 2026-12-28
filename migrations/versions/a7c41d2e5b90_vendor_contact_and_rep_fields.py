"""vendor contact and rep fields

Revision ID: a7c41d2e5b90
Revises: 92e8a80952c5
Create Date: 2026-12-28

Luke-supplied contact/rep fields for the curated vendor directory. All
nullable: the R365 mirror sync seeds names only, and the directory UI
flags the empty fields as pending rather than rendering blank-looking
complete data.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7c41d2e5b90"
down_revision: Union[str, None] = "92e8a80952c5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("vendors") as batch:
        batch.add_column(sa.Column("phone", sa.String(length=40), nullable=True))
        batch.add_column(sa.Column("email", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("address", sa.String(length=500), nullable=True))
        batch.add_column(sa.Column("rep_name", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("rep_contact", sa.String(length=200), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("vendors") as batch:
        batch.drop_column("rep_contact")
        batch.drop_column("rep_name")
        batch.drop_column("address")
        batch.drop_column("email")
        batch.drop_column("phone")
