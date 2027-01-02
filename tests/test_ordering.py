"""Ordering control tests: week math, budget arithmetic, lane transitions,
permissions, and the settings / bar-manager views (OD-6)."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import sqlalchemy as sa

from app.analytics.budget import (
    last_r365_sync,
    remaining_after,
    spent_ratio,
    venue_ordering_status,
)
from app.analytics.periods import current_week
from app.extensions import db
from app.models import LaneChangeEvent, User, VenueOrderingSettings
from app.models.catalog import Ingredient
from app.models.purchasing import Invoice, InvoiceLine, R365SyncState, Vendor

WEDNESDAY = date(2026, 3, 11)  # inside the Mon Mar 9 – Sun Mar 15 week
PREVIOUS_MONDAY = date(2026, 3, 2)  # the week before


def _login(client, user):
    return client.post(
        "/login",
        data={"email": user.email, "password": "test-password-123"},
        follow_redirects=False,
    )


def _settings(venue, lane="green", budget="500.00", user_id=None):
    row = VenueOrderingSettings(
        venue_id=venue.id,
        weekly_budget_amount=Decimal(budget),
        lane=lane,
        lane_set_by_user_id=user_id,
    )
    db.session.add(row)
    db.session.flush()
    return row


# --- Pure week + budget math -------------------------------------------------


@pytest.mark.parametrize(
    ("anchor", "start"),
    [
        (date(2026, 3, 9), date(2026, 3, 9)),  # Monday starts its own week
        (WEDNESDAY, date(2026, 3, 9)),
        (date(2026, 3, 15), date(2026, 3, 9)),  # Sunday ends the same week
        (date(2026, 3, 16), date(2026, 3, 16)),  # next Monday rolls forward
    ],
)
def test_current_week_is_fixed_monday_through_sunday(anchor, start):
    week = current_week(anchor)
    assert week.start == start
    assert week.end == start.fromordinal(start.toordinal() + 6)
    assert week.days == 7


def test_remaining_after_is_never_clamped():
    assert remaining_after(Decimal("500"), Decimal("300")) == Decimal("200")
    assert remaining_after(Decimal("500"), Decimal("500")) == 0
    # Over budget shows the negative number honestly (OD-6 decision).
    assert remaining_after(Decimal("500"), Decimal("612.50")) == Decimal("-112.50")


def test_spent_ratio_and_its_guards():
    assert spent_ratio(Decimal("250"), Decimal("500")) == 0.5
    assert spent_ratio(Decimal("750"), Decimal("500")) == 1.5
    assert spent_ratio(Decimal("10"), Decimal("0")) is None
    assert spent_ratio(Decimal("10"), Decimal("-5")) is None


# --- Lane transitions ---------------------------------------------------------


def test_transition_records_event_and_updates_lane(app, venue):
    row = _settings(venue, lane="green")
    changer = uuid.uuid4()

    event = row.transition("yellow", user_id=changer, note="back to menu only")

    assert row.lane == "yellow"
    assert row.lane_set_by_user_id == changer
    assert row.lane_set_at is not None
    assert event.old_lane == "green"
    assert event.new_lane == "yellow"
    assert event.note == "back to menu only"
    assert event.venue_id == venue.id


@pytest.mark.parametrize(("old", "new"), [("green", "yellow"), ("yellow", "red"), ("red", "green")])
def test_every_lane_pair_is_allowed(app, venue, old, new):
    row = _settings(venue, lane=old)
    event = row.transition(new, user_id=None)
    assert (event.old_lane, event.new_lane) == (old, new)


def test_transition_unknown_lane_raises_value_error(app, venue):
    row = _settings(venue, lane="green")
    with pytest.raises(ValueError, match="Unknown ordering lane"):
        row.transition("purple", user_id=None)


def test_transition_same_lane_raises_value_error(app, venue):
    row = _settings(venue, lane="green")
    with pytest.raises(ValueError, match="already in lane"):
        row.transition("green", user_id=None)


def test_guidance_is_the_single_source_of_words(app):
    # The three lane definitions are Luke's verbatim; every surface renders
    # from this one dict, so a wording change is one edit.
    assert set(VenueOrderingSettings.LANE_GUIDANCE) == {"green", "yellow", "red"}
    assert "freeze" in VenueOrderingSettings.LANE_GUIDANCE["red"]
    assert "No experimental" in VenueOrderingSettings.LANE_GUIDANCE["yellow"]


# --- Spend-to-date status ------------------------------------------------------


def test_status_without_settings_or_invoices_is_all_pending(app, venue):
    status = venue_ordering_status(db.session, venue, WEDNESDAY)

    assert status.lane is None
    assert status.budget is None
    assert status.spent is None
    assert status.remaining is None
    assert (status.week.start, status.week.end) == (date(2026, 3, 9), date(2026, 3, 15))


def _beverage_invoice(venue, invoice_date, line_total="10.00", category="spirit"):
    ingredient = Ingredient(
        name=f"Ing-{uuid.uuid4().hex[:8]}", category=category, base_unit="oz"
    )
    vendor = Vendor(name=f"Vendor-{uuid.uuid4().hex[:8]}")
    db.session.add_all([ingredient, vendor])
    db.session.flush()
    invoice = Invoice(
        venue_id=venue.id,
        vendor_id=vendor.id,
        invoice_number=f"INV-{uuid.uuid4().hex[:8]}",
        invoice_date=invoice_date,
    )
    db.session.add(invoice)
    db.session.flush()
    db.session.add(
        InvoiceLine(
            invoice_id=invoice.id,
            line_number=1,
            ingredient_id=ingredient.id,
            quantity=Decimal("10"),
            unit_of_measure="oz",
            unit_cost=Decimal("1.00"),
            line_total=Decimal(line_total),
        )
    )


def test_status_counts_only_current_week_beverage_lines(app, venue):
    _settings(venue, lane="yellow", budget="500.00")
    _beverage_invoice(venue, date(2026, 3, 10), line_total="30.00")  # in week
    _beverage_invoice(venue, PREVIOUS_MONDAY, line_total="999.00")  # last week
    _beverage_invoice(venue, date(2026, 3, 12), line_total="12.50", category="food")
    db.session.commit()

    status = venue_ordering_status(db.session, venue, WEDNESDAY)

    assert status.spent == Decimal("30.00")
    assert status.remaining == Decimal("470.00")


def test_status_remaining_goes_negative_over_budget(app, venue):
    _settings(venue, lane="green", budget="20.00")
    _beverage_invoice(venue, date(2026, 3, 10), line_total="33.00")
    db.session.commit()

    status = venue_ordering_status(db.session, venue, WEDNESDAY)

    assert status.remaining == Decimal("-13.00")


def test_last_r365_sync_reads_the_latest_checkpoint(app):
    assert last_r365_sync(db.session) is None
    db.session.add(R365SyncState(entity="Transaction", last_sync_at=None))
    db.session.add(
        R365SyncState(entity="TransactionDetail", last_sync_at=datetime.now(UTC))
    )
    db.session.commit()

    assert last_r365_sync(db.session) is not None


# --- Permissions ----------------------------------------------------------------


@pytest.mark.parametrize("url", ["/ordering", f"/ordering/{uuid.uuid4()}"])
def test_ordering_views_require_login(client, url):
    response = client.get(url, follow_redirects=False)
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_viewer_cannot_reach_settings_or_venue_pages(app, client, venue):
    viewer = User(email="viewer@example.com", name="Viewer", role="viewer")
    viewer.set_password("test-password-123")
    db.session.add(viewer)
    db.session.commit()
    _login(client, viewer)

    assert client.get("/ordering").status_code == 403
    assert client.get(f"/ordering/{venue.id}").status_code == 403


def test_bar_manager_sees_only_own_venue(app, client, venue, other_venue, bar_manager_user):
    _settings(venue, lane="yellow", budget="500.00")
    db.session.commit()
    _login(client, bar_manager_user)

    own = client.get(f"/ordering/{venue.id}")
    assert own.status_code == 200
    html = own.get_data(as_text=True)
    assert "Menu items only, up to the budget." in html  # lane guidance, verbatim
    assert "$500" in html

    assert client.get(f"/ordering/{other_venue.id}").status_code == 403
    assert client.get("/ordering").status_code == 403  # settings is management-only


def test_leadership_can_reach_settings(app, client, venue):
    leader = User(email="lead@example.com", name="Leader", role="leadership")
    leader.set_password("test-password-123")
    db.session.add(leader)
    db.session.commit()
    _login(client, leader)

    assert client.get("/ordering").status_code == 200


# --- Views: settings page ---------------------------------------------------------


def test_settings_page_shows_no_budget_set_state(app, client, user, venue):
    _login(client, user)
    response = client.get("/ordering")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Harborline Public House" in html
    assert "no budget set" in html


def test_admin_sets_budget_and_lane(app, client, user, venue):
    _login(client, user)

    response = client.post(
        f"/ordering/{venue.id}/settings",
        data={"budget": "750", "lane": "yellow"},
        follow_redirects=True,
    )

    html = response.get_data(as_text=True)
    assert "$750" in html
    row = db.session.scalar(
        sa.select(VenueOrderingSettings).where(VenueOrderingSettings.venue_id == venue.id)
    )
    assert row is not None and row.lane == "yellow"
    # Setup records no lane event — history starts at the first change.
    assert db.session.scalar(sa.select(sa.func.count(LaneChangeEvent.id))) == 0


def test_admin_updates_budget_without_touching_lane(app, client, user, venue):
    _settings(venue, lane="yellow", budget="500.00")
    db.session.commit()
    _login(client, user)

    client.post(f"/ordering/{venue.id}/settings", data={"budget": "600"})

    row = db.session.scalar(
        sa.select(VenueOrderingSettings).where(VenueOrderingSettings.venue_id == venue.id)
    )
    assert row.weekly_budget_amount == Decimal("600")
    assert row.lane == "yellow"
    assert db.session.scalar(sa.select(sa.func.count(LaneChangeEvent.id))) == 0


def test_invalid_budget_is_rejected(app, client, user, venue):
    _login(client, user)

    response = client.post(
        f"/ordering/{venue.id}/settings", data={"budget": "not-a-number"}
    )

    assert response.status_code == 302
    assert db.session.scalar(sa.select(sa.func.count(VenueOrderingSettings.id))) == 0


# --- Views: red confirm flow --------------------------------------------------------


def test_entering_red_asks_for_confirmation_first(app, client, user, venue):
    _settings(venue, lane="green")
    db.session.commit()
    _login(client, user)

    response = client.post(
        f"/ordering/{venue.id}/settings",
        data={"budget": "500", "lane": "red", "note": "something broke"},
    )

    html = response.get_data(as_text=True)
    assert "Confirm lane change" in html
    assert "freeze" in html
    # Nothing applied yet: the lane is untouched and nothing is logged.
    row = db.session.scalar(
        sa.select(VenueOrderingSettings).where(VenueOrderingSettings.venue_id == venue.id)
    )
    assert row.lane == "green"
    assert db.session.scalar(sa.select(sa.func.count(LaneChangeEvent.id))) == 0


def test_confirmed_red_move_is_logged(app, client, user, venue):
    _settings(venue, lane="green")
    db.session.commit()
    _login(client, user)

    client.post(
        f"/ordering/{venue.id}/settings",
        data={"budget": "500", "lane": "red", "note": "freeze it", "confirmed": "1"},
        follow_redirects=True,
    )

    row = db.session.scalar(
        sa.select(VenueOrderingSettings).where(VenueOrderingSettings.venue_id == venue.id)
    )
    assert row.lane == "red"
    assert row.lane_set_by_user_id == user.id
    event = db.session.scalar(sa.select(LaneChangeEvent))
    assert (event.old_lane, event.new_lane, event.note) == ("green", "red", "freeze it")


def test_lifting_red_also_confirms_and_history_renders(app, client, user, venue):
    _settings(venue, lane="red")
    db.session.commit()
    _login(client, user)

    unconfirmed = client.post(
        f"/ordering/{venue.id}/settings", data={"budget": "500", "lane": "green"}
    )
    assert "Confirm lane change" in unconfirmed.get_data(as_text=True)

    confirmed = client.post(
        f"/ordering/{venue.id}/settings",
        data={"budget": "500", "lane": "green", "confirmed": "1"},
        follow_redirects=True,
    )
    html = confirmed.get_data(as_text=True)
    assert "green → red" not in html
    assert "red → green" in html  # the audit trail names the actual move
    assert user.email in html


def test_green_yellow_moves_need_no_confirmation(app, client, user, venue):
    _settings(venue, lane="green")
    db.session.commit()
    _login(client, user)

    response = client.post(
        f"/ordering/{venue.id}/settings",
        data={"budget": "500", "lane": "yellow"},
        follow_redirects=True,
    )

    assert "Confirm lane change" not in response.get_data(as_text=True)
    assert db.session.scalar(sa.select(sa.func.count(LaneChangeEvent.id))) == 1


# --- Views: bar-manager page ----------------------------------------------------------


def test_venue_page_empty_state_without_budget(app, client, venue, bar_manager_user):
    _login(client, bar_manager_user)

    response = client.get(f"/ordering/{venue.id}")

    html = response.get_data(as_text=True)
    assert "No budget set yet" in html
    assert "Ordering control" in html  # names where the fix lives


def test_venue_page_pending_state_without_invoices(app, client, venue, bar_manager_user):
    _settings(venue, lane="green", budget="400.00")
    db.session.commit()
    _login(client, bar_manager_user)

    response = client.get(f"/ordering/{venue.id}")

    html = response.get_data(as_text=True)
    assert "No beverage invoices recorded this week yet" in html
    assert "no sync on record" in html  # freshness says so, never a silent zero


def test_venue_page_shows_budget_bar_and_freshness(app, client, venue, bar_manager_user):
    from app.analytics.budget import today_in

    _settings(venue, lane="green", budget="400.00")
    # The page computes the week from today in the venue's timezone, so the
    # invoice must land in that real week to be counted as spend-to-date.
    week = current_week(today_in(venue.timezone))
    _beverage_invoice(venue, date.fromordinal(week.start.toordinal() + 1), line_total="100.00")
    db.session.add(
        R365SyncState(
            entity="Transaction",
            max_row_version=1,
            last_sync_at=datetime(2027, 1, 2, 4, 30),
        )
    )
    db.session.commit()
    _login(client, bar_manager_user)

    response = client.get(f"/ordering/{venue.id}")

    html = response.get_data(as_text=True)
    assert "$400" in html
    assert "$100.00" in html
    assert "$300.00" in html  # remaining
    assert "budget-fill" in html
    assert "Jan 2, 2027" in html  # data through the last R365 sync


def test_venue_page_unknown_venue_404s(app, client, user):
    _login(client, user)
    assert client.get(f"/ordering/{uuid.uuid4()}").status_code == 404


# --- CLI: bar-manager accounts ----------------------------------------------------


def test_create_user_cli_binds_bar_manager_to_venue(app, venue):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=[
            "create-user",
            "--email",
            "mgr@venue.com",
            "--name",
            "Bar Manager",
            "--role",
            "bar_manager",
            "--venue",
            venue.code,
            "--password",
            "s3cret-pw",
        ]
    )
    assert result.exit_code == 0, result.output

    user = db.session.scalar(sa.select(User).where(User.email == "mgr@venue.com"))
    assert user is not None
    assert user.role == "bar_manager"
    assert user.venue_id == venue.id


def test_create_user_cli_requires_venue_for_bar_manager(app, venue):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=[
            "create-user",
            "--email",
            "mgr2@venue.com",
            "--name",
            "Bar Manager",
            "--role",
            "bar_manager",
            "--password",
            "s3cret-pw",
        ]
    )
    assert result.exit_code != 0
    assert "--venue" in result.output


def test_create_user_cli_rejects_unknown_venue(app):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=[
            "create-user",
            "--email",
            "mgr3@venue.com",
            "--name",
            "Bar Manager",
            "--role",
            "bar_manager",
            "--venue",
            "nope",
            "--password",
            "s3cret-pw",
        ]
    )
    assert result.exit_code != 0
    assert "No venue with code" in result.output
