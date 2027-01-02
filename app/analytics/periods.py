"""Reporting-window resolution for the dashboard.

The dashboard is anchored to the newest business date present in the data
rather than "today", so the pages stay meaningful before ingestion catches
up (and with fixture data). Every scope (group or single venue) resolves its
own anchor from `daily_sales`.
"""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.sales import DailySales


@dataclass(frozen=True)
class Period:
    """An inclusive date range."""

    start: date
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def prior(self) -> "Period":
        """The equal-length window immediately before this one."""
        prior_end = self.start - timedelta(days=1)
        return Period(start=prior_end - timedelta(days=self.days - 1), end=prior_end)


@dataclass(frozen=True)
class Window:
    """Current reporting period plus its prior comparison window."""

    current: Period
    prior: Period


def resolve_window(
    session: Session, venue_ids: list, days: int
) -> Window | None:
    """Anchor a `days`-long window at the newest business date in scope.

    Returns None when the scope has no sales data at all, so callers can
    render an empty state instead of a wall of zeros.
    """
    if not venue_ids:
        return None
    anchor = session.scalar(
        sa.select(sa.func.max(DailySales.business_date)).where(
            DailySales.venue_id.in_(venue_ids)
        )
    )
    if anchor is None:
        return None
    current = Period(start=anchor - timedelta(days=days - 1), end=anchor)
    return Window(current=current, prior=current.prior())


def last_full_week(anchor: date) -> Period:
    """The most recent complete Mon–Sun week on or before `anchor`.

    Weeks run Monday–Sunday so Fri/Sat sit intact in one week. An anchor on
    Monday–Saturday lands in an incomplete week, so the complete week is the
    one ending the Sunday just passed; an anchor on Sunday ends that week.
    """
    week_end = anchor - timedelta(days=(anchor.weekday() + 1) % 7)
    return Period(start=week_end - timedelta(days=6), end=week_end)



@dataclass(frozen=True)
class MonthAvailability:
    """A calendar month that has DailySales rows, with its footprint.

    Drives the reports page month picker and the per-venue download
    buttons: `venues` counts the distinct venues with sales rows that
    month, so a month where only one venue synced still shows honestly.
    """

    year: int
    month: int
    venues: int
    rows: int

    @property
    def period(self) -> "Period":
        return month_period(self.year, self.month)

    @property
    def label(self) -> str:
        return f"{calendar.month_name[self.month]} {self.year}"


def month_period(year: int, month: int) -> Period:
    """The inclusive Period spanning calendar month `year`-`month`.

    Calendar-anchored on purpose: ownership reports are about a named
    month, not the newest business date, so this never reuses
    `resolve_window`'s data-driven anchor.
    """
    last_day = calendar.monthrange(year, month)[1]
    return Period(start=date(year, month, 1), end=date(year, month, last_day))


def available_months(session: Session) -> list[MonthAvailability]:
    """Months with DailySales rows, ascending, with per-month venue counts.

    Uses `extract` (not `date_trunc`) so the same query runs on Postgres
    and the sqlite test database.
    """
    year_part = sa.extract("year", DailySales.business_date)
    month_part = sa.extract("month", DailySales.business_date)
    rows = session.execute(
        sa.select(
            year_part,
            month_part,
            sa.func.count(sa.distinct(DailySales.venue_id)),
            sa.func.count(),
        )
        .group_by(year_part, month_part)
        .order_by(year_part, month_part)
    ).all()
    return [
        MonthAvailability(year=int(y), month=int(m), venues=int(venues), rows=int(n))
        for y, m, venues, n in rows
    ]
def current_week(anchor: date) -> Period:
    """The Mon–Sun calendar week containing `anchor`, today included.

    A weekly budget is a planning construct, so unlike `resolve_window`'s
    data-anchored windows it moves with the calendar, never with sync
    coverage (OD-6 decision 2) — spend-to-date is whatever has invoiced so
    far inside this fixed window.
    """
    start = anchor - timedelta(days=anchor.weekday())
    return Period(start=start, end=start + timedelta(days=6))
