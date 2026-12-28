"""Reservation covers, at the venue × business-date grain.

The OpenTable minimal ingest (D7) aggregates reservation party sizes per
venue per day into this table — deliberately separate from
`DailyVenueTotals.check_count`, which counts Toast checks. Reservation
covers and POS checks answer different questions (booked demand vs
actual traffic) and arrive from different systems; the performance views
render both when both exist.
"""

import uuid
from datetime import date

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models.base import TimestampMixin


class DailyCovers(TimestampMixin, db.Model):
    """One row per venue and business date: guest covers from reservations.

    `covers` is the total party size of counted (not cancelled / no-show)
    reservations; `reservations_count` is how many reservations made up
    that total. `source` names the feed that produced the row so a future
    second source can coexist.
    """

    __tablename__ = "daily_covers"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    venue_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("venues.id", ondelete="restrict"), nullable=False, index=True
    )
    business_date: Mapped[date] = mapped_column(sa.Date, nullable=False, index=True)
    covers: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    reservations_count: Mapped[int | None] = mapped_column(sa.Integer)
    source: Mapped[str] = mapped_column(sa.String(20), nullable=False, default="opentable")
    # OpenTable restaurant id the reservation feed came from, for traceability.
    source_venue_ref: Mapped[str | None] = mapped_column(sa.String(120))

    __table_args__ = (
        sa.UniqueConstraint(
            "venue_id", "business_date", "source", name="uq_daily_covers_venue_date_source"
        ),
    )
