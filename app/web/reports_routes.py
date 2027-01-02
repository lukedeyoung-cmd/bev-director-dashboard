"""Monthly ownership reports: picker page and one-click downloads.

Reports are a leadership artifact (admin + leadership only) — OD-6's
venue-scoped authorization will extend access per venue later. The
download is a standalone printable HTML document served with
`Content-Disposition: attachment`, following the digest-preview pattern
of rendering a template to a string and returning it as a Response.
"""

import calendar
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from flask import Blueprint, Response, abort, render_template, request
from flask_login import current_user, login_required

from app.analytics.metrics import venue_rankings
from app.analytics.monthly import group_venue_mixes, monthly_report, venue_data_throughs
from app.analytics.periods import MonthAvailability, available_months, month_period
from app.extensions import db
from app.models.venue import Venue

reports_bp = Blueprint("reports", __name__)

# Roles that may run ownership reports. Viewers get 403; signed-out
# visitors hit login_required first and are redirected to login.
REPORT_ROLES = ("admin", "leadership")


def _gate_reports() -> None:
    """403 unless the signed-in user holds a report-capable role."""
    if current_user.role not in REPORT_ROLES:
        abort(403)


def _active_venues() -> list[Venue]:
    """Active venues in the dashboard's display order (name ascending)."""
    return list(
        db.session.scalars(sa.select(Venue).where(Venue.is_active).order_by(Venue.name)).all()
    )


def _selected_month(months: list[MonthAvailability]) -> tuple[int, int] | None:
    """The (year, month) to report on.

    Explicit `?year=`/`?month=` are honored even when the month has no
    data — the report itself discloses the gap in pending states — while
    missing or malformed params fall back to the newest month with data,
    the same lenient-parse-and-default idiom as `_requested_days`.
    """
    raw_year, raw_month = request.args.get("year"), request.args.get("month")
    if raw_year and raw_month:
        try:
            year, month = int(raw_year), int(raw_month)
        except ValueError:
            year, month = None, None
        if year is not None and 2000 <= year <= 2100 and 1 <= month <= 12:
            return year, month
    return (months[-1].year, months[-1].month) if months else None


@reports_bp.get("/reports")
@login_required
def index():
    """Picker page: month pills plus one download button per scope."""
    _gate_reports()
    months = available_months(db.session)
    year_month = _selected_month(months)
    return render_template(
        "reports.html",
        title="Reports",
        months=months,
        selected=year_month,
        selected_label=(
            next((m.label for m in months if (m.year, m.month) == year_month), None)
            if year_month
            else None
        ),
        venues=_active_venues(),
    )


@reports_bp.get("/reports/download")
@login_required
def download():
    """The standalone report document, forced to download as a file."""
    _gate_reports()
    months = available_months(db.session)
    year_month = _selected_month(months)
    if year_month is None:
        abort(404)
    year, month = year_month

    venue_param = request.args.get("venue", "all")
    if venue_param == "all":
        venue = None
        venues = _active_venues()
        venue_ids = [v.id for v in venues]
        slug = "group"
        heading = "Group Overview"
    else:
        try:
            venue_id = uuid.UUID(venue_param)
        except ValueError:
            abort(404)
        venue = db.session.get(Venue, venue_id)
        if venue is None:
            abort(404)
        venues = [venue]
        venue_ids = [venue.id]
        slug = venue.code
        heading = venue.name

    period = month_period(year, month)
    report = monthly_report(db.session, venue_ids, period)
    venue_rows = None
    venue_mixes = None
    if venue is None:
        venue_rows = venue_rankings(db.session, period)
        venue_mixes = group_venue_mixes(db.session, venue_ids, period)

    throughs = venue_data_throughs(db.session, venues, period)
    freshness = [(v.name, throughs[v.id]) for v in venues]

    html = render_template(
        "report_month.html",
        heading=heading,
        month_label=f"{calendar.month_name[month]} {year}",
        generated_at=datetime.now(UTC),
        venues=venues,
        report=report,
        venue_rows=venue_rows,
        venue_mixes=venue_mixes,
        freshness=freshness,
    )
    filename = f"beverage-report-{slug}-{year}-{month:02d}.html"
    return Response(
        html,
        mimetype="text/html",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
