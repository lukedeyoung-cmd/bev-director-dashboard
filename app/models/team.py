"""Beverage-program staff hierarchy: venue-scoped people and reporting lines.

Team data exists only with Luke (OD-5 locked decision), so this schema is
built to accept partial input gracefully: `reports_to_id` is nullable — a
NULL means "answers to nobody named yet" — and the tree builder renders any
member it cannot place as its own root rather than dropping or erroring.
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.models.base import TimestampMixin


class StaffMember(TimestampMixin, db.Model):
    """One person on a venue's beverage roster.

    `position` is free text (e.g. "Beverage Manager", "Head Bartender")
    because role titles vary by venue; the hierarchy comes from
    `reports_to_id`, not from the title.
    """

    __tablename__ = "staff_members"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    venue_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("venues.id", ondelete="cascade"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    position: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    reports_to_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("staff_members.id", ondelete="set null"), index=True
    )
    is_active: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=True)

    reports_to: Mapped["StaffMember | None"] = relationship(
        remote_side=[id], backref="direct_reports"
    )

    def __repr__(self) -> str:  # pragma: no cover — debugging aid only
        return f"<StaffMember {self.name!r} {self.position!r}>"
