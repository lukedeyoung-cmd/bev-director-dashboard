"""Insights & recommendations panel: the digest alert machinery, surfaced in the UI.

One source of truth: the panel calls the same build_alerts functions the email
digest uses (app/digest/builder.py), so the web page and the email can never
disagree about what fired. The anchor convention matches the dashboard — the
newest business date in scope, not "yesterday" by the clock.

Pure functions over (session, venue_ids, thresholds): no Flask, no templates.
"""

from dataclasses import dataclass
from datetime import date, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.analytics.metrics import cost_summary
from app.analytics.periods import Period
from app.digest.builder import (
    Alert,
    AlertThresholds,
    _venue_days,
    build_alerts,
)
from app.models.sales import DailySales

# Cost-kind alerts (variance, price change) need invoice data; the panel's
# quiet state says so explicitly instead of looking like a bare empty box.
COST_ALERT_KINDS = ("cost_variance", "price_change", "low_inventory")


@dataclass(frozen=True)
class InsightsPanel:
    """Everything the insights panel renders for one scope."""

    business_date: date
    alerts: list[Alert]
    cost_data_present: bool


def build_insights(
    session: Session,
    venue_ids: list,
    thresholds: AlertThresholds | None = None,
) -> InsightsPanel | None:
    """Assemble the panel for one scope (group or single venue).

    Returns None when the scope has no sales data at all — the caller renders
    nothing rather than an empty box (the panel only exists inside the
    has-data branch of the page).
    """
    if not venue_ids:
        return None
    day = session.scalar(
        sa.select(sa.func.max(DailySales.business_date)).where(
            DailySales.venue_id.in_(venue_ids)
        )
    )
    if day is None:
        return None

    venue_days = [v for v in _venue_days(session, day) if v.venue_id in set(venue_ids)]
    if not venue_days:
        return None

    alerts = build_alerts(session, venue_days, day, thresholds or AlertThresholds())
    # Same cost-data probe the variance alert uses: trailing 7 days.
    cost = cost_summary(session, venue_ids, Period(start=day - timedelta(days=6), end=day))
    return InsightsPanel(
        business_date=day,
        alerts=alerts,
        cost_data_present=cost is not None and cost.theoretical_cost is not None,
    )


__all__ = ["COST_ALERT_KINDS", "InsightsPanel", "build_insights"]
