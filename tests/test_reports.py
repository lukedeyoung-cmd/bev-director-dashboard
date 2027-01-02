"""Monthly reports: period helpers, aggregation, picker page, downloads."""

import uuid
from datetime import date

import sqlalchemy as sa

from app.analytics.monthly import COST_PENDING, SALES_PENDING, monthly_report
from app.analytics.periods import available_months, month_period
from app.extensions import db
from app.fixtures import seed_fixtures
from app.models import User
from app.models.catalog import PosItem
from app.models.sales import DailySales
from app.models.venue import Venue

MONTH = date(2026, 3, 31)  # seed fixtures end inside March 2026


def _login(client, user):
    return client.post(
        "/login",
        data={"email": user.email, "password": "test-password-123"},
        follow_redirects=False,
    )


def _make_user(role: str) -> User:
    user = User(email=f"{role}@example.com", name=role.title(), role=role)
    user.set_password("test-password-123")
    db.session.add(user)
    db.session.commit()
    return user


def _seed_march():
    seed_fixtures(end_date=MONTH)


def _active_venue_ids() -> list:
    return list(db.session.scalars(sa.select(Venue.id).where(Venue.is_active)).all())


def _hlp_id() -> uuid.UUID:
    return db.session.scalar(sa.select(Venue.id).where(Venue.code == "HLP"))


# ---------- period helpers ----------


def test_month_period_spans_calendar_month():
    period = month_period(2026, 3)
    assert period.start == date(2026, 3, 1)
    assert period.end == date(2026, 3, 31)
    assert period.days == 31


def test_month_period_handles_leap_february_and_year_end():
    leap = month_period(2024, 2)
    assert leap.end == date(2024, 2, 29)
    assert leap.days == 29
    assert month_period(2026, 12).end == date(2026, 12, 31)
    assert month_period(2026, 1).start == date(2026, 1, 1)


def test_available_months_counts_venues_per_month(app):
    with app.app_context():
        venues = [Venue(name=f"V{i}", code=f"AV{i}") for i in range(2)]
        db.session.add_all(venues)
        db.session.flush()
        day_sets = ([date(2026, 3, 5), date(2026, 4, 2)], [date(2026, 3, 8)])
        for venue, days in zip(venues, day_sets, strict=True):
            item = PosItem(
                venue_id=venue.id,
                pos_guid=f"test-item-{venue.code}",
                name="Draft IPA",
                item_type="menu_item",
                category="beer",
                unit_price=8,
            )
            db.session.add(item)
            db.session.flush()
            for day in days:
                db.session.add(
                    DailySales(
                        venue_id=venue.id,
                        business_date=day,
                        pos_item_id=item.id,
                        category="beer",
                        quantity_sold=1,
                        gross_sales=10,
                        discount_total=0,
                        net_sales=10,
                    )
                )
        db.session.commit()

        months = available_months(db.session)
        assert [(m.year, m.month, m.venues) for m in months] == [(2026, 3, 2), (2026, 4, 1)]
        assert months[0].label == "March 2026"
        assert months[0].period == month_period(2026, 3)


# ---------- aggregation ----------


def test_monthly_report_seeded_month(app):
    with app.app_context():
        _seed_march()
        report = monthly_report(db.session, _active_venue_ids(), month_period(2026, 3))

        assert report["data_through"] == MONTH
        assert report["cost_through"] is not None

        sales = report["sales"]
        assert sales.present
        assert sales.data.net_sales > 0
        assert sales.data.prior_net_sales is None  # February has no fixture rows

        mix = report["mix"]
        assert mix.present
        for slice_ in mix.data:
            assert 0.0 <= slice_.share <= 1.0

        assert report["movers_top"].present  # prior month empty: every item is a mover
        # With an empty prior month the "losers" are the smallest positive
        # movers (item_movers' documented behavior), not pending.

        assert report["discounts"].present

        cost = report["cost"]
        assert cost.present
        assert cost.data.partial_coverage is True  # HLP + CVN costed, four venues in scope
        assert cost.data.costed_venues == 2
        assert cost.data.cogs_pct is not None

        purchasing = report["purchasing"]
        assert purchasing.present
        assert purchasing.data.invoice_count == 4  # two invoices per costed venue


def test_monthly_report_empty_month_carries_pending_reasons(app):
    with app.app_context():
        _seed_march()
        report = monthly_report(db.session, _active_venue_ids(), month_period(2026, 5))

        assert report["data_through"] is None
        assert not report["sales"].present
        assert report["sales"].pending == SALES_PENDING
        assert not report["mix"].present
        assert not report["cost"].present
        assert report["cost"].pending == COST_PENDING
        assert not report["purchasing"].present


# ---------- routes ----------


def test_reports_requires_login(client):
    response = client.get("/reports")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_reports_viewer_forbidden(client, user, app):
    with app.app_context():
        viewer = _make_user("viewer")
        assert _login(client, viewer).status_code == 302
        assert client.get("/reports").status_code == 403
        assert client.get("/reports/download?venue=all").status_code == 403


def test_reports_picker_renders_for_admin(client, user, app):
    with app.app_context():
        _seed_march()
    assert _login(client, user).status_code == 302

    response = client.get("/reports")
    assert response.status_code == 200
    assert "Harborline Public House" in response.text  # per-venue download button
    assert "Group overview" in response.text
    assert "March 2026" in response.text  # month pill
    assert "is-active" in response.text


def test_reports_picker_empty_state(client, user):
    assert _login(client, user).status_code == 302
    response = client.get("/reports")
    assert response.status_code == 200
    assert "No sales data yet." in response.text
    assert "Group overview" not in response.text


def test_download_venue_report(client, user, app):
    with app.app_context():
        _seed_march()
        hlp = _hlp_id()
    assert _login(client, user).status_code == 302

    response = client.get(f"/reports/download?venue={hlp}&year=2026&month=3")
    assert response.status_code == 200
    assert response.headers["Content-Disposition"] == (
        'attachment; filename="beverage-report-HLP-2026-03.html"'
    )
    body = response.text
    assert "Harborline Public House" in body
    assert "March 2026" in body
    # All six sections, in the committed order.
    assert "1 · Sales overview" in body
    assert "2 · Beverage category mix" in body
    assert "3 · Beverage cost" in body
    assert "4 · Purchasing notes" in body
    assert "5 · Insights &amp; watch items" in body
    assert "Data honesty" in body
    # Live cost numbers render for the costed venue (fixtures carry invoices).
    assert "Beverage COGS%" in body
    assert "Data through March 31, 2026" in body


def test_download_group_report(client, user, app):
    with app.app_context():
        _seed_march()
    assert _login(client, user).status_code == 302

    response = client.get("/reports/download?venue=all&year=2026&month=3")
    assert response.status_code == 200
    assert response.headers["Content-Disposition"] == (
        'attachment; filename="beverage-report-group-2026-03.html"'
    )
    body = response.text
    assert "Group Overview" in body
    assert "Portfolio total" in body
    assert "Harborline Public House" in body  # per-venue rows
    assert "no data this month" not in body  # every fixture venue sold in March
    # Group scope has 2 of 4 venues costed -> the coverage disclosure shows.
    assert "of 4 venues" in body


def test_download_unknown_or_malformed_venue_404(client, user, app):
    with app.app_context():
        _seed_march()
    assert _login(client, user).status_code == 302

    missing = client.get(f"/reports/download?venue={uuid.uuid4()}&year=2026&month=3")
    assert missing.status_code == 404
    malformed = client.get("/reports/download?venue=not-a-uuid&year=2026&month=3")
    assert malformed.status_code == 404


def test_download_empty_month_shows_pending_states(client, user, app):
    with app.app_context():
        _seed_march()
    assert _login(client, user).status_code == 302

    response = client.get("/reports/download?venue=all&year=2026&month=5")
    assert response.status_code == 200
    assert SALES_PENDING in response.text
    assert COST_PENDING in response.text


def test_download_bad_month_falls_back_to_latest(client, user, app):
    with app.app_context():
        _seed_march()
    assert _login(client, user).status_code == 302

    response = client.get("/reports/download?venue=all&year=banana&month=13")
    assert response.status_code == 200
    assert "March 2026" in response.text  # newest month with data
