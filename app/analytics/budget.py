"""Weekly purchasing budgets and ordering lanes (OD-6).

Spend math reuses `cost_summary()` and the `INGREDIENT_COST_CATEGORIES`
tuple unchanged — one definition of beverage spend across the whole app.
Budget/remaining arithmetic is pure and unit-tested; session access lives
at the edge of this module. Everything computes on page render: the week is
a window, the lane is a value, and nothing runs on a schedule.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.analytics.metrics import cost_summary
from app.analytics.periods import Period, current_week
from app.models.ordering import LaneChangeEvent, VenueOrderingSettings
from app.models.purchasing import R365SyncState
from app.models.venue import Venue


@dataclass(frozen=True)
class VenueOrderingStatus:
    """One venue's lane, weekly budget, and spend-to-date, render-ready.

    `spent` is None when the venue has no beverage invoices in the current
    week (an explicit pending state, never a silent zero); `remaining` is
    None when either side is unknown, and may be negative — over budget is
    shown honestly, never clamped.
    """

    venue_id: uuid.UUID
    venue_name: str
    lane: str | None
    lane_set_at: datetime | None
    budget: Decimal | None
    spent: Decimal | None
    remaining: Decimal | None
    week: Period


def remaining_after(budget: Decimal, spent: Decimal) -> Decimal:
    """Budget minus spent; negative means over budget (never clamped)."""
    return budget - spent


def spent_ratio(spent: Decimal, budget: Decimal) -> float | None:
    """Spent as a fraction of budget (1.0 = at budget); None when budget ≤ 0."""
    if budget <= 0:
        return None
    return float(spent / budget)


def last_r365_sync(session: Session) -> datetime | None:
    """The most recent successful R365 sync checkpoint, for freshness lines."""
    return session.scalar(sa.select(sa.func.max(R365SyncState.last_sync_at)))


def venue_ordering_status(session: Session, venue: Venue, anchor: date) -> VenueOrderingStatus:
    """One venue's budget + lane + spend-to-date for the week containing `anchor`."""
    settings = session.scalar(
        sa.select(VenueOrderingSettings).where(VenueOrderingSettings.venue_id == venue.id)
    )
    week = current_week(anchor)
    summary = cost_summary(session, [venue.id], week)
    spent = summary.actual_cost if summary is not None else None
    budget = settings.weekly_budget_amount if settings is not None else None
    remaining = (
        remaining_after(budget, spent) if budget is not None and spent is not None else None
    )
    return VenueOrderingStatus(
        venue_id=venue.id,
        venue_name=venue.name,
        lane=settings.lane if settings is not None else None,
        lane_set_at=settings.lane_set_at if settings is not None else None,
        budget=budget,
        spent=spent,
        remaining=remaining,
        week=week,
    )


def recent_lane_changes(
    session: Session, venue_id: uuid.UUID | None = None, limit: int = 50
) -> list[LaneChangeEvent]:
    """Newest-first lane events, optionally scoped to one venue.

    Each event's venue and changer names resolve by join at render time —
    the audit rows themselves are never denormalized.
    """
    query = sa.select(LaneChangeEvent).order_by(LaneChangeEvent.changed_at.desc())
    if venue_id is not None:
        query = query.where(LaneChangeEvent.venue_id == venue_id)
    return list(session.scalars(query.limit(limit)).all())


def venue_names_by_id(session: Session, venue_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Venue names for the audit table, resolved in one query."""
    if not venue_ids:
        return {}
    return dict(
        session.execute(sa.select(Venue.id, Venue.name).where(Venue.id.in_(venue_ids))).all()
    )


def today_in(timezone_name: str) -> date:
    """Today's date in a venue's timezone (the calendar week is local)."""
    return datetime.now(ZoneInfo(timezone_name)).date()
