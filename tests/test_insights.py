"""Insights panel tests: shared alert source of truth, thresholds, rendering.

The panel must agree with the email digest — both call build_alerts, so the
agreement test asserts the same alert set from the same session state.
"""

import datetime as dt
from decimal import Decimal

from app.analytics.insights import build_insights
from app.digest.builder import AlertThresholds, build_digest
from app.extensions import db
from app.models.catalog import PosItem
from app.models.sales import DailySales
from app.models.venue import Venue

ANCHOR = dt.date(2026, 3, 10)


def _seed_sales(venue, pos_item, business_date, qty, gross, discount, net):
    db.session.add(
        DailySales(
            venue_id=venue.id,
            business_date=business_date,
            pos_item_id=pos_item.id,
            category=pos_item.category,
            quantity_sold=Decimal(str(qty)),
            gross_sales=Decimal(str(gross)),
            discount_total=Decimal(str(discount)),
            net_sales=Decimal(str(net)),
        )
    )


def _swing_fixture():
    """Two venues: Dockside swings +241% vs its trailing mean, Harborline +31%.

    Mirrors tests/test_digest.py's two_venues + baseline seeding so the
    threshold cases (above/below) are proven against the same shape of data.
    """
    harbor = Venue(name="Harborline Public House", code="HAR")
    dock = Venue(name="Dockside Taproom", code="DOC")
    db.session.add_all([harbor, dock])
    db.session.flush()

    harbor_ipa = PosItem(
        venue_id=harbor.id,
        pos_guid="g-ipa",
        name="Draft IPA",
        item_type="menu_item",
        category="beer",
        unit_price=Decimal("8.00"),
    )
    harbor_baseline = PosItem(
        venue_id=harbor.id,
        pos_guid="g-baseline-har",
        name="Baseline Pour",
        item_type="menu_item",
        category="beer",
        unit_price=Decimal("8.00"),
    )
    dock_pint = PosItem(
        venue_id=dock.id,
        pos_guid="g-pint",
        name="Pilsner Pint",
        item_type="menu_item",
        category="beer",
        unit_price=Decimal("7.00"),
    )
    dock_baseline = PosItem(
        venue_id=dock.id,
        pos_guid="g-baseline-doc",
        name="Baseline Pour",
        item_type="menu_item",
        category="beer",
        unit_price=Decimal("7.00"),
    )
    db.session.add_all([harbor_ipa, harbor_baseline, dock_pint, dock_baseline])
    db.session.flush()

    _seed_sales(harbor, harbor_ipa, ANCHOR, 100, 1000, 50, 950)
    _seed_sales(dock, dock_pint, ANCHOR, 143, 1000, 0, 1000)
    for offset in range(1, 29):
        day = ANCHOR - dt.timedelta(days=offset)
        _seed_sales(harbor, harbor_baseline, day, 137, 1100, 0, 1100)
        _seed_sales(dock, dock_baseline, day, 43, 300, 0, 300)
    db.session.commit()
    return harbor, dock


def _no_alert_thresholds() -> AlertThresholds:
    """Thresholds nothing can clear — the panel's quiet state."""
    return AlertThresholds(swing_pct=10_000.0, swing_floor=Decimal("999999"))


# --- insight function -------------------------------------------------------


def test_build_insights_flags_swing_above_threshold(app):
    harbor, dock = _swing_fixture()
    panel = build_insights(db.session, [harbor.id, dock.id])
    assert panel is not None
    assert panel.business_date == ANCHOR
    kinds = [a.kind for a in panel.alerts]
    assert "sales_swing" in kinds
    dock_messages = [a.message for a in panel.alerts if "DOC" in a.message]
    assert dock_messages, "Dockside's +241% swing should be flagged"
    all_messages = " ".join(a.message for a in panel.alerts)
    assert "Harborline" not in all_messages


def test_build_insights_quiet_below_threshold(app):
    """Same data, thresholds nothing clears: zero alerts, quiet state flag."""
    harbor, dock = _swing_fixture()
    panel = build_insights(db.session, [harbor.id, dock.id], _no_alert_thresholds())
    assert panel is not None
    assert panel.alerts == []
    assert panel.cost_data_present is False


def test_build_insights_no_data_returns_none(app):
    venue = Venue(name="Empty House", code="EMP")
    db.session.add(venue)
    db.session.commit()
    assert build_insights(db.session, [venue.id]) is None


def test_build_insights_single_venue_scope(app):
    """A venue page's scope only surfaces that venue's alerts."""
    harbor, dock = _swing_fixture()
    panel = build_insights(db.session, [dock.id])
    assert panel is not None
    assert [a.kind for a in panel.alerts] == ["sales_swing"]
    assert "DOC" in panel.alerts[0].message


# --- digest agreement (one shared function, tested once) ---------------------


def test_panel_and_digest_agree_on_alert_set(app):
    """Web panel and email digest must produce the identical alert list."""
    harbor, dock = _swing_fixture()
    thresholds = AlertThresholds()
    panel = build_insights(db.session, [harbor.id, dock.id], thresholds)
    digest = build_digest(db.session, dashboard_url="https://x", thresholds=thresholds)
    assert panel is not None and digest is not None
    assert [(a.kind, a.message) for a in panel.alerts] == [
        (a.kind, a.message) for a in digest.alerts
    ]


# --- page rendering ----------------------------------------------------------


def _login(client, user):
    return client.post(
        "/login",
        data={"email": user.email, "password": "test-password-123"},
        follow_redirects=False,
    )


def test_group_page_renders_insights_panel(app, client, user):
    _swing_fixture()
    assert _login(client, user).status_code == 302
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert "Insights" in response.text
    assert "same alerts as the morning digest" in response.text
    assert "Sales swing" in response.text
    assert "DOC" in response.text


def test_group_page_renders_quiet_state_when_no_alerts(app, client, user):
    """Alerts exist as a concept but none fire: quiet state, not an empty box."""
    _swing_fixture()
    # Raise the swing threshold via config so nothing fires on the page.
    app.config["DIGEST_SWING_PCT"] = 10_000.0
    app.config["DIGEST_SWING_FLOOR"] = "999999"
    assert _login(client, user).status_code == 302
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert "All clear — no anomalies flagged." in response.text
    assert "activate once cost data lands" in response.text


def test_venue_page_renders_insights_panel(app, client, user):
    harbor, dock = _swing_fixture()
    assert _login(client, user).status_code == 302
    response = client.get(f"/venues/{dock.id}")
    assert response.status_code == 200
    assert "Insights" in response.text
    assert "Sales swing" in response.text


def test_venue_page_without_data_has_no_panel(app, client, user):
    venue = Venue(name="Quiet House", code="QTH")
    db.session.add(venue)
    db.session.commit()
    assert _login(client, user).status_code == 302
    response = client.get(f"/venues/{venue.id}")
    assert response.status_code == 200
    assert "No sales data yet" in response.text
    assert "Insights" not in response.text
