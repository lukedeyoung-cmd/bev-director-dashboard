"""Monthly ownership report aggregation.

Assembles the dashboard's own metric functions over a fixed calendar month
so a downloaded report and the dashboard cards can never disagree. Sections
that have no data carry an explicit pending reason — never a silent blank —
because the report's job at an ownership meeting is to make gaps legible.

Cost and purchasing numbers come from the normalized invoice tables, which
stay empty until the R365 normalization sync runs; those sections render
their pending state in production until then. That is data sequencing,
not a defect.
"""

import uuid
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.analytics.metrics import (
    ZERO,
    CategorySlice,
    _dec,
    category_mix,
    cost_summary,
    discount_watch,
    item_movers,
    sales_summary,
)
from app.analytics.periods import Period, Window, month_period
from app.models.purchasing import Invoice, Vendor
from app.models.sales import DailySales, DailyVenueTotals
from app.models.venue import Venue

# Reasons shown verbatim in the report when a section has nothing to show.
SALES_PENDING = "No sales data for this month yet — the Toast sync has not covered it."
MIX_PENDING = "No beverage category data for this month yet."
MOVERS_PENDING = "Not enough beverage history to rank item movement for this month."
DISCOUNTS_PENDING = "No discount, comp, or void activity recorded this month."
COST_PENDING = (
    "Cost data pending — normalized invoice data (R365) has not landed for this month yet."
)
PURCHASING_PENDING = (
    "Purchasing data pending — normalized invoice data (R365) has not landed for this "
    "month yet."
)


@dataclass(frozen=True)
class Section:
    """One report section: its data, or the reason it is absent."""

    data: object
    pending: str | None

    @property
    def present(self) -> bool:
        return self.pending is None


def _section(data: object, pending: str) -> Section:
    return Section(data=data, pending=None if data else pending)


@dataclass(frozen=True)
class VendorSpend:
    """One vendor's invoiced spend for the month."""

    vendor_name: str
    invoice_count: int
    total: Decimal


@dataclass(frozen=True)
class PurchasingNotes:
    """Month purchasing totals with vendor concentration, top vendors first."""

    invoice_count: int
    total_spend: Decimal
    vendors: list[VendorSpend]


@dataclass(frozen=True)
class ChecksSummary:
    """Check counts (the cover proxy from Toast order totals) for the month."""

    check_count: int
    prior_check_count: int | None
    avg_check: Decimal | None


def _previous_month_period(period: Period) -> Period:
    """The full calendar month immediately before `period`'s month."""
    if period.start.month == 1:
        return month_period(period.start.year - 1, 12)
    return month_period(period.start.year, period.start.month - 1)


def _prior_year_period(period: Period) -> Period:
    return month_period(period.start.year - 1, period.start.month)


def _data_through(session: Session, venue_ids: list[uuid.UUID], period: Period) -> date | None:
    """Newest business date within the month, or None when the month is empty."""
    scope = DailySales.venue_id.in_(venue_ids) if venue_ids else sa.false()
    return session.scalar(
        sa.select(sa.func.max(DailySales.business_date)).where(
            scope, DailySales.business_date.between(period.start, period.end)
        )
    )


def _cost_through(session: Session, venue_ids: list[uuid.UUID], period: Period) -> date | None:
    """Newest invoice date within the month, or None when none are normalized."""
    scope = Invoice.venue_id.in_(venue_ids) if venue_ids else sa.false()
    return session.scalar(
        sa.select(sa.func.max(Invoice.invoice_date)).where(
            scope, Invoice.invoice_date.between(period.start, period.end)
        )
    )


def _month_net(session: Session, venue_ids: list[uuid.UUID], period: Period) -> Decimal | None:
    """Net sales for a calendar month, or None when the month has no rows."""
    scope = DailySales.venue_id.in_(venue_ids) if venue_ids else sa.false()
    net = session.scalar(
        sa.select(sa.func.coalesce(sa.func.sum(DailySales.net_sales), 0)).where(
            scope, DailySales.business_date.between(period.start, period.end)
        )
    )
    return _dec(net) if net else None


def _checks_summary(
    session: Session, venue_ids: list[uuid.UUID], period: Period, net_sales: Decimal
) -> ChecksSummary | None:
    """Check counts for the month plus average check (net / checks).

    DailyVenueTotals is the digest's cover proxy: OpenTable covers are
    feature-flagged and nearly absent, checks come from the same Toast
    sync as the sales rows.
    """
    scope = DailyVenueTotals.venue_id.in_(venue_ids) if venue_ids else sa.false()

    def _count(p: Period) -> int:
        return int(
            session.scalar(
                sa.select(sa.func.coalesce(sa.func.sum(DailyVenueTotals.check_count), 0)).where(
                    scope, DailyVenueTotals.business_date.between(p.start, p.end)
                )
            )
        )

    checks = _count(period)
    if checks == 0:
        return None
    prior_checks = _count(_previous_month_period(period))
    return ChecksSummary(
        check_count=checks,
        prior_check_count=prior_checks or None,
        avg_check=_dec(net_sales / checks) if net_sales else None,
    )


def _purchasing_notes(
    session: Session, venue_ids: list[uuid.UUID], period: Period, limit: int = 5
) -> PurchasingNotes | None:
    """Invoice counts and vendor spend concentration for the month."""
    scope = Invoice.venue_id.in_(venue_ids) if venue_ids else sa.false()
    rows = session.execute(
        sa.select(
            Vendor.name,
            sa.func.count(Invoice.id),
            sa.func.coalesce(sa.func.sum(Invoice.total), 0),
        )
        .select_from(Invoice)
        .join(Vendor, Vendor.id == Invoice.vendor_id)
        .where(scope, Invoice.invoice_date.between(period.start, period.end))
        .group_by(Vendor.name)
        .order_by(sa.func.sum(Invoice.total).desc())
    ).all()
    if not rows:
        return None
    vendors = [
        VendorSpend(vendor_name=name, invoice_count=int(count), total=_dec(total))
        for name, count, total in rows[:limit]
    ]
    return PurchasingNotes(
        invoice_count=int(sum(count for _, count, _ in rows)),
        total_spend=sum((v.total for v in vendors), ZERO),
        vendors=vendors,
    )


def monthly_report(session: Session, venue_ids: list[uuid.UUID], period: Period) -> dict:
    """Assemble every section of the monthly report for one scope.

    Returns a plain dict so templates never touch the ORM. Each section is
    a `Section` carrying its data (dataclass or list) plus the pending
    reason shown verbatim when the month has no data for it.

    Comparisons anchor on full calendar months — previous month and same
    month last year — never `Period.prior()`, which slides an
    equal-length window across month boundaries.
    """
    data_through = _data_through(session, venue_ids, period)
    cost_through = _cost_through(session, venue_ids, period)

    prior_month = _previous_month_period(period)
    prior_year = _prior_year_period(period)

    sales_data = None
    checks = None
    prior_net = _month_net(session, venue_ids, prior_month)
    prior_year_net = _month_net(session, venue_ids, prior_year)
    if data_through is not None:
        sales_data = sales_summary(session, venue_ids, period)
        # sales_summary's own prior field compares an equal-length sliding
        # window; the report compares full calendar months, so re-anchor it.
        sales_data = replace(sales_data, prior_net_sales=prior_net)
        checks = _checks_summary(session, venue_ids, period, sales_data.net_sales)

    mix_data = category_mix(session, venue_ids, period) if data_through is not None else []
    movers_data = (
        item_movers(session, venue_ids, Window(current=period, prior=prior_month))
        if data_through is not None
        else ([], [])
    )
    discounts_data = (
        discount_watch(session, venue_ids, period) if data_through is not None else []
    )

    cost_data = cost_summary(session, venue_ids, period)
    purchasing_data = _purchasing_notes(session, venue_ids, period)

    return {
        "period": period,
        "data_through": data_through,
        "cost_through": cost_through,
        "prior_month_net": prior_net,
        "prior_year_net": prior_year_net,
        "sales": _section(sales_data, SALES_PENDING),
        "checks": _section(checks, SALES_PENDING),
        "mix": _section(mix_data or None, MIX_PENDING),
        "movers_top": _section(movers_data[0] or None, MOVERS_PENDING),
        "movers_bottom": _section(movers_data[1] or None, MOVERS_PENDING),
        "discounts": _section(discounts_data or None, DISCOUNTS_PENDING),
        "cost": _section(cost_data, COST_PENDING),
        "purchasing": _section(purchasing_data, PURCHASING_PENDING),
    }


def group_venue_mixes(
    session: Session, venue_ids: list[uuid.UUID], period: Period
) -> list[tuple[str, list[CategorySlice]]]:
    """Per-venue category mixes for the group overview's mix rows."""
    mixes: list[tuple[str, list[CategorySlice]]] = []
    for venue in session.scalars(
        sa.select(Venue).where(Venue.id.in_(venue_ids)).order_by(Venue.name)
    ).all():
        slices = category_mix(session, [venue.id], period)
        if slices:
            mixes.append((venue.name, slices))
    return mixes



def venue_data_throughs(
    session: Session, venues: list[Venue], period: Period
) -> dict[uuid.UUID, date | None]:
    """Newest business date within the month per venue, for the freshness summary.

    Venues with no rows that month map to None, so the report header can say
    so instead of omitting them.
    """
    venue_ids = [v.id for v in venues]
    scope = DailySales.venue_id.in_(venue_ids) if venue_ids else sa.false()
    latest = dict(
        session.execute(
            sa.select(DailySales.venue_id, sa.func.max(DailySales.business_date))
            .where(scope, DailySales.business_date.between(period.start, period.end))
            .group_by(DailySales.venue_id)
        ).all()
    )
    return {v.id: latest.get(v.id) for v in venues}


__all__ = [
    "ChecksSummary",
    "PurchasingNotes",
    "Section",
    "VendorSpend",
    "group_venue_mixes",
    "monthly_report",
    "venue_data_throughs",
]
