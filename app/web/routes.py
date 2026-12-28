"""Web UI routes: group rollup and per-venue drill-down."""

import uuid
from datetime import timedelta
from decimal import Decimal

import sqlalchemy as sa
from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from flask_login import login_required

from app.analytics import (
    category_mix,
    cost_summary,
    covers_summary,
    daily_trend,
    discount_watch,
    item_movers,
    last_full_week,
    period_stats,
    resolve_window,
    sales_summary,
    venue_rankings,
)
from app.analytics.charts import line_chart, mix_bar
from app.analytics.insights import build_insights
from app.analytics.periods import Period
from app.digest.builder import AlertThresholds
from app.extensions import db
from app.models.venue import Venue

web_bp = Blueprint("web", __name__)

# Range choices for the window selector (?days=7|14|28).
RANGE_CHOICES = (7, 14, 28)


def _requested_days() -> int:
    raw = request.args.get("days", "14")
    try:
        days = int(raw)
    except ValueError:
        return 14
    return days if days in RANGE_CHOICES else 14


def _active_venue_ids() -> list[uuid.UUID]:
    return list(
        db.session.scalars(sa.select(Venue.id).where(Venue.is_active)).all()
    )


def _range_links(days: int) -> list[tuple[int, str, bool]]:
    return [
        (option, url_for("web.dashboard", days=option), option == days)
        for option in RANGE_CHOICES
    ]


@web_bp.route("/")
@login_required
def index():
    return redirect(url_for("web.dashboard"))


@web_bp.route("/dashboard")
@login_required
def dashboard():
    days = _requested_days()
    venue_ids = _active_venue_ids()
    venues = db.session.scalars(sa.select(Venue).where(Venue.is_active).order_by(Venue.name)).all()
    data = _build_scope(venue_ids, days, range_links=_range_links(days))
    return render_template("dashboard.html", data=data, venues=venues, title="Group overview")


@web_bp.route("/venues/<uuid:venue_id>")
@login_required
def venue_detail(venue_id: uuid.UUID):
    venue = db.session.get(Venue, venue_id)
    if venue is None:
        abort(404)
    days = _requested_days()
    data = _build_scope([venue.id], days, range_links=None)
    venues = db.session.scalars(sa.select(Venue).where(Venue.is_active).order_by(Venue.name)).all()
    return render_template(
        "venue.html", data=data, venue=venue, venues=venues, title=venue.name
    )


def _opentable_state(venue_ids: list[uuid.UUID], period) -> dict:
    """Feature-flag state for the covers panel.

    While the flag is off the panel does not render at all; once on, the
    page must show either data or the explicit pending-credentials state —
    never a silent blank. `period` is None when the scope has no sales
    window at all, which leaves the panel in its pending state.
    """
    enabled = bool(current_app.config["OPENTABLE_ENABLED"])
    summary = (
        covers_summary(db.session, venue_ids, period)
        if enabled and period is not None
        else None
    )
    return {"enabled": enabled, "summary": summary}


def _insights_state(venue_ids: list[uuid.UUID]) -> dict:
    """Insights panel data via the digest's shared alert functions.

    Thresholds come from the same config keys the email digest reads, so the
    web panel and the email agree on what fired — one source of truth.
    """
    thresholds = AlertThresholds(
        swing_pct=float(current_app.config.get("DIGEST_SWING_PCT", 40.0)),
        swing_floor=Decimal(str(current_app.config.get("DIGEST_SWING_FLOOR", "200"))),
        variance_pct=float(current_app.config.get("DIGEST_VARIANCE_PCT", 10.0)),
        price_pct=float(current_app.config.get("DIGEST_PRICE_PCT", 10.0)),
    )
    return {"panel": build_insights(db.session, venue_ids, thresholds)}


def _build_scope(
    venue_ids: list[uuid.UUID], days: int, *, range_links: list | None
) -> dict:
    """Assemble every dashboard section for one scope (group or single venue)."""
    window = resolve_window(db.session, venue_ids, days)
    if window is None:
        return {
            "has_data": False,
            "days": days,
            "range_links": range_links,
            "opentable": _opentable_state(venue_ids, None),
            "insights": {"panel": None},
        }

    session = db.session
    summary = sales_summary(session, venue_ids, window.current)
    trend = daily_trend(session, venue_ids, window)
    mix = category_mix(session, venue_ids, window.current)
    cost = cost_summary(session, venue_ids, window.current)
    top_movers, bottom_movers = item_movers(session, venue_ids, window)

    # Previous-day card: anchor day vs the same weekday one week earlier.
    anchor = window.current.end
    day_stats = period_stats(
        session,
        venue_ids,
        Period(start=anchor, end=anchor),
        Period(start=anchor - timedelta(days=7), end=anchor - timedelta(days=7)),
    )
    # Last-complete-week card: most recent full Mon–Sun vs the week before.
    week = last_full_week(anchor)
    week_stats = period_stats(session, venue_ids, week, week.prior())

    return {
        "has_data": True,
        "days": days,
        "range_links": range_links,
        "window": window,
        "summary": summary,
        "trend": trend,
        "trend_svg": line_chart(trend),
        "mix": mix,
        "mix_svg": mix_bar(mix),
        "cost": cost,
        "rankings": venue_rankings(session, window.current) if len(venue_ids) > 1 else None,
        "top_movers": top_movers,
        "bottom_movers": bottom_movers,
        "discounts": discount_watch(session, venue_ids, window.current),
        "day_stats": day_stats,
        "week_stats": week_stats,
        "opentable": _opentable_state(venue_ids, window.current),
        "insights": _insights_state(venue_ids),
    }
