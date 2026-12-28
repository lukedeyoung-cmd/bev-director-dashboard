"""Team hierarchy UI: per-venue and portfolio-wide org trees.

Same shape as the vendor directory: a thin blueprint over pure analytics
functions, login-protected, with the mandatory explicit empty state —
team data exists only with Luke (OD-5 locked decision).
"""

import uuid

import sqlalchemy as sa
from flask import Blueprint, abort, render_template
from flask_login import login_required

from app.analytics.org_tree import portfolio_org_trees, venue_org_tree
from app.extensions import db
from app.models.venue import Venue

team_bp = Blueprint("team", __name__)


@team_bp.get("/team")
@login_required
def portfolio():
    """Portfolio-wide hierarchy: one tree per venue that has staff."""
    trees = portfolio_org_trees(db.session)
    staffed_ids = {tree.venue_id for tree in trees}
    pending_venues = list(
        db.session.scalars(
            sa.select(Venue)
            .where(Venue.is_active, Venue.id.not_in(staffed_ids))
            .order_by(Venue.name)
        ).all()
    )
    return render_template(
        "team.html",
        title="Team",
        trees=trees,
        pending_venues=pending_venues,
    )


@team_bp.get("/venues/<uuid:venue_id>/team")
@login_required
def venue_team(venue_id: uuid.UUID):
    """One venue's hierarchy; empty state until Luke supplies the roster."""
    venue = db.session.get(Venue, venue_id)
    if venue is None:
        abort(404)
    tree = venue_org_tree(db.session, venue.id, venue.name)
    return render_template(
        "venue_team.html",
        title=f"{venue.name} team",
        venue=venue,
        tree=tree,
    )
