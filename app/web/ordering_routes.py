"""Ordering control UI: per-venue weekly budgets and green/yellow/red lanes.

Two surfaces (OD-6):

- `/ordering` — management-only settings page: every venue's budget, lane,
  and spend-to-date, plus the venue's lane-change history (the audit trail).
- `/ordering/<venue_id>` — the bar-manager page: lane banner, budget-vs-spend
  bar, freshness line, and recent lane changes for their own venue only.

The lane guides and records; it never blocks R365. Lane moves to or from
red pass through a server-rendered confirmation (the emergency dial gets
friction), and every confirmed change appends one LaneChangeEvent.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy.orm import Session

from app.analytics.budget import (
    last_r365_sync,
    recent_lane_changes,
    today_in,
    venue_names_by_id,
    venue_ordering_status,
)
from app.auth.guards import can_access_venue, role_required
from app.extensions import db
from app.models.ordering import LaneChangeEvent, VenueOrderingSettings
from app.models.user import User
from app.models.venue import Venue

ordering_bp = Blueprint("ordering", __name__)


@ordering_bp.get("/ordering")
@role_required("admin", "leadership")
def settings():
    """Every venue's budget + lane + spend-to-date, and the lane history."""
    venues = db.session.scalars(
        db.select(Venue).where(Venue.is_active).order_by(Venue.name)
    ).all()
    # The calendar week is local to each venue, not to the server clock.
    statuses = [
        venue_ordering_status(db.session, venue, today_in(venue.timezone)) for venue in venues
    ]
    changes = recent_lane_changes(db.session)
    return render_template(
        "ordering_settings.html",
        title="Ordering control",
        statuses=statuses,
        changes=changes,
        lanes=VenueOrderingSettings.LANES,
        venue_names=venue_names_by_id(db.session, [change.venue_id for change in changes]),
        changer_names=_changer_names(db.session, changes),
    )


@ordering_bp.post("/ordering/<uuid:venue_id>/settings")
@role_required("admin", "leadership")
def update_venue(venue_id: uuid.UUID):
    """Set a venue's weekly budget and/or move its lane, with confirm on red.

    Creating the settings row (first-time setup) records no lane event —
    the audit history starts at the first change.
    """
    venue = db.session.get(Venue, venue_id)
    if venue is None:
        abort(404)

    settings_row = db.session.scalar(
        db.select(VenueOrderingSettings).where(VenueOrderingSettings.venue_id == venue_id)
    )
    budget = _budget_or_none(request.form.get("budget"))
    if budget is None:
        flash("Budget must be a positive dollar amount.", "error")
        return redirect(url_for("ordering.settings"))

    target_lane = request.form.get("lane")
    if target_lane is None:
        target_lane = settings_row.lane if settings_row is not None else "green"
    lane_changes = settings_row is not None and target_lane != settings_row.lane

    if (
        settings_row is not None
        and lane_changes
        and {settings_row.lane, target_lane} & VenueOrderingSettings.CONFIRM_LANES
        and request.form.get("confirmed") != "1"
    ):
        # Red entry/exit: render the confirmation interstitial instead of
        # applying. The confirm page re-posts this form with confirmed=1.
        return render_template(
            "ordering_confirm.html",
            title=f"Confirm lane change · {venue.name}",
            venue=venue,
            budget=budget,
            settings_lane=settings_row.lane,
            lane_guidance=VenueOrderingSettings.LANE_GUIDANCE,
            target_lane=target_lane,
            note=request.form.get("note", "").strip() or None,
        )

    if settings_row is None:
        settings_row = VenueOrderingSettings(
            venue_id=venue_id,
            weekly_budget_amount=budget,
            lane=target_lane,
            lane_set_by_user_id=current_user.id,
            lane_set_at=datetime.now(UTC),
        )
        db.session.add(settings_row)
        flash(
            f"Weekly budget for {venue.name} set to ${budget:,.0f}, lane {target_lane}.",
            "success",
        )
    else:
        settings_row.weekly_budget_amount = budget
        if lane_changes:
            event = settings_row.transition(
                target_lane,
                user_id=current_user.id,
                note=request.form.get("note", "").strip() or None,
            )
            db.session.add(event)
            flash(f"{venue.name} lane moved {event.old_lane} → {event.new_lane}.", "success")
        else:
            flash(f"Weekly budget for {venue.name} set to ${budget:,.0f}.", "success")
    db.session.commit()
    return redirect(url_for("ordering.settings"))


@ordering_bp.get("/ordering/<uuid:venue_id>")
@login_required
def venue_page(venue_id: uuid.UUID):
    """One venue's ordering page: lane banner, budget bar, recent changes."""
    venue = db.session.get(Venue, venue_id)
    if venue is None:
        abort(404)
    if not can_access_venue(current_user, venue.id):
        abort(403)
    status = venue_ordering_status(db.session, venue, today_in(venue.timezone))
    changes = recent_lane_changes(db.session, venue_id=venue.id, limit=10)
    return render_template(
        "ordering_venue.html",
        title=f"{venue.name} ordering",
        venue=venue,
        status=status,
        changes=changes,
        lane_guidance=VenueOrderingSettings.LANE_GUIDANCE,
        changer_names=_changer_names(db.session, changes),
        freshness=last_r365_sync(db.session),
    )


def _changer_names(session: Session, events: list[LaneChangeEvent]) -> dict[uuid.UUID, str]:
    """Emails for the events' changers, resolved in one query for the tables."""
    user_ids = {event.changed_by_user_id for event in events} - {None}
    if not user_ids:
        return {}
    rows = session.execute(
        db.select(User.id, User.email).where(User.id.in_(user_ids))
    ).all()
    return dict(rows)


def _budget_or_none(raw: str | None) -> Decimal | None:
    """A positive budget amount from the form, or None (invalid input)."""
    if raw is None or not raw.strip():
        return None
    try:
        amount = Decimal(raw.strip())
    except InvalidOperation:
        return None
    return amount if amount > 0 else None
