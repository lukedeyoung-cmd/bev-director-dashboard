"""OpenTable covers panel view tests: flag-off, pending state, data state."""

from datetime import date

import sqlalchemy as sa

from app.extensions import db
from app.fixtures import seed_fixtures
from app.models.reservations import DailyCovers
from app.models.sales import DailySales
from app.models.venue import Venue


def _login(client, user):
    return client.post(
        "/login",
        data={"email": user.email, "password": "test-password-123"},
        follow_redirects=False,
    )


def _enable_flag(app, enabled=True):
    app.config["OPENTABLE_ENABLED"] = enabled


def test_covers_panel_hidden_when_flag_off(client, user):
    _login(client, user)
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert "Reservation covers" not in response.text
    assert "OpenTable pending credentials" not in response.text


def test_covers_panel_shows_pending_state_when_enabled_without_data(client, user, app):
    _enable_flag(app)
    _login(client, user)
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert "OpenTable pending credentials." in response.text


def test_covers_panel_shows_pending_state_even_without_sales_data(client, user, app):
    _enable_flag(app)
    _login(client, user)
    response = client.get("/dashboard")
    # No sales at all: the no-sales empty state renders, and the covers
    # panel must still be explicit about pending credentials — never blank.
    assert "No sales data yet." in response.text
    assert "OpenTable pending credentials." in response.text


def test_covers_panel_renders_ingested_covers(client, user, app):
    with app.app_context():
        seed_fixtures(end_date=date(2026, 3, 10))
        anchor = db.session.scalar(sa.select(sa.func.max(DailySales.business_date)))
        for venue in db.session.scalars(sa.select(Venue)).all():
            db.session.add(
                DailyCovers(
                    venue_id=venue.id,
                    business_date=anchor,
                    covers=42,
                    reservations_count=18,
                    source="opentable",
                    source_venue_ref="118427",
                )
            )
        db.session.commit()
    _enable_flag(app)
    _login(client, user)

    response = client.get("/dashboard?days=7")
    assert response.status_code == 200
    assert "Reservation covers" in response.text
    assert "Covers booked" in response.text
    assert "42" in response.text
    assert "OpenTable pending credentials" not in response.text


def test_venue_page_renders_pending_state(client, user, app):
    with app.app_context():
        venue = Venue(name="Dicey's", code="diceys", timezone="America/Chicago", is_active=True)
        db.session.add(venue)
        db.session.commit()
        venue_id = venue.id
    _enable_flag(app)
    _login(client, user)

    response = client.get(f"/venues/{venue_id}")
    assert response.status_code == 200
    assert "OpenTable pending credentials." in response.text
