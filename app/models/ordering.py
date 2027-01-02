"""Ordering control: per-venue weekly budgets and green/yellow/red lanes.

OD-6. One current budget + lane per venue (a venue attribute, not per-week
rows — a new week is created by the calendar, spend recomputes on demand),
plus an append-only audit trail of lane changes. The lane guides behavior;
it never blocks anything in R365.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models.base import TimestampMixin


class VenueOrderingSettings(TimestampMixin, db.Model):
    """The one current weekly beverage budget and ordering lane for a venue.

    A budget that is the same every week until changed is a venue attribute:
    the Mon–Sun spend window rolls and the numbers recompute on page render,
    so nothing has to run on Monday. `lane_set_by_user_id` / `lane_set_at`
    snapshot who last touched the lane; the full history lives in
    `LaneChangeEvent` (history starts at the first change — creating the
    settings row records no event).
    """

    __tablename__ = "venue_ordering_settings"

    LANES = ("green", "yellow", "red")
    # Luke's lane definitions, verbatim — the single source every surface
    # renders (venue page, settings page, tests), never paraphrased per page.
    LANE_GUIDANCE = {
        "green": (
            "Order for the menu up to the budget. Sample bottles for "
            "collective tasting with the bar management team are also fine."
        ),
        "yellow": "Menu items only, up to the budget. No experimental or non-menu purchases.",
        "red": "Ordering freeze. Emergencies only.",
    }
    # Lane moves follow the repo's state-machine idiom; for lanes every move
    # to a different lane is allowed, and future rules (e.g. "cannot lift a
    # red freeze without a note") get an obvious home here.
    ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
        "green": frozenset({"yellow", "red"}),
        "yellow": frozenset({"green", "red"}),
        "red": frozenset({"green", "yellow"}),
    }
    # Entering or leaving red is the emergency dial — the UI asks for
    # confirmation first. The confirm is friction for humans, not a rule the
    # model enforces: a confirmed move passes straight through.
    CONFIRM_LANES = frozenset({"red"})

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    venue_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("venues.id"), unique=True, nullable=False
    )
    weekly_budget_amount: Mapped[Decimal] = mapped_column(sa.Numeric(12, 2), nullable=False)
    lane: Mapped[str] = mapped_column(
        sa.Enum(*LANES, name="ordering_lane", native_enum=False),
        nullable=False,
        default="green",
    )
    lane_set_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="set null")
    )
    lane_set_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    def transition(
        self,
        new_lane: str,
        *,
        user_id: uuid.UUID | None,
        note: str | None = None,
    ) -> "LaneChangeEvent":
        """Move to a new lane and append the audit event (uncommitted).

        Raises ValueError on an unknown lane, a same-lane "move", or (per
        the idiom) any disallowed transition; the caller decides how to
        surface that (routes flash, tests assert).
        """
        if new_lane not in self.LANES:
            raise ValueError(f"Unknown ordering lane: {new_lane!r}")
        if new_lane == self.lane:
            raise ValueError(f"Venue is already in lane {new_lane!r}")
        allowed = self.ALLOWED_TRANSITIONS.get(self.lane, frozenset())
        if new_lane not in allowed:
            raise ValueError(f"Cannot move ordering lane from {self.lane!r} to {new_lane!r}")
        event = LaneChangeEvent(
            venue_id=self.venue_id,
            old_lane=self.lane,
            new_lane=new_lane,
            changed_by_user_id=user_id,
            note=note,
        )
        self.lane = new_lane
        self.lane_set_by_user_id = user_id
        self.lane_set_at = datetime.now(UTC)
        return event

    def __repr__(self) -> str:  # pragma: no cover — debugging aid only
        return f"<VenueOrderingSettings venue={self.venue_id} lane={self.lane}>"


class LaneChangeEvent(db.Model):
    """Append-only audit trail: who moved a venue's lane, when, from → to.

    No TimestampMixin on purpose — events are immutable, so `updated_at`
    would be a lie; `changed_at` is written once at insert. Rows are never
    deleted or edited; `old_lane=None` never occurs because setting the
    initial lane at setup is not a change.
    """

    __tablename__ = "lane_change_events"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    venue_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("venues.id"), nullable=False, index=True
    )
    old_lane: Mapped[str] = mapped_column(
        sa.Enum(*VenueOrderingSettings.LANES, name="ordering_lane", native_enum=False),
        nullable=False,
    )
    new_lane: Mapped[str] = mapped_column(
        sa.Enum(*VenueOrderingSettings.LANES, name="ordering_lane", native_enum=False),
        nullable=False,
    )
    changed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="set null")
    )
    changed_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    note: Mapped[str | None] = mapped_column(sa.String(500))

    def __repr__(self) -> str:  # pragma: no cover — debugging aid only
        return f"<LaneChangeEvent venue={self.venue_id} {self.old_lane}->{self.new_lane}>"
