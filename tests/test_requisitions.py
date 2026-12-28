"""Requisition tests: state machine, cross-venue pricing, views, empty states."""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.analytics.requisition import (
    latest_unit_costs,
    product_catalog,
    requisition_summary,
)
from app.extensions import db
from app.models import Ingredient, Invoice, InvoiceLine, Requisition, Vendor
from app.models.venue import Venue

END_DATE = date(2026, 3, 10)


def _login(client, user):
    return client.post(
        "/login",
        data={"email": user.email, "password": "test-password-123"},
        follow_redirects=False,
    )


def _venue(name: str, code: str) -> Venue:
    venue = Venue(name=name, code=code)
    db.session.add(venue)
    return venue


def _vendor() -> Vendor:
    """The shared test vendor — unique name, so reused across seeds."""
    vendor = db.session.scalars(
        select(Vendor).where(Vendor.name == "Test Distributor")
    ).first()
    if vendor is None:
        vendor = Vendor(name="Test Distributor", external_ref=f"t-{uuid.uuid4()}")
        db.session.add(vendor)
    return vendor


def _ingredient(name: str, base_unit: str = "oz") -> Ingredient:
    ingredient = Ingredient(
        name=name, category="spirit", base_unit=base_unit, external_ref=f"t-{uuid.uuid4()}"
    )
    db.session.add(ingredient)
    return ingredient


def _invoice(venue: Venue, vendor: Vendor, invoice_date: date, number: str) -> Invoice:
    invoice = Invoice(
        venue_id=venue.id,
        vendor_id=vendor.id,
        invoice_number=number,
        invoice_date=invoice_date,
        total=Decimal("0"),
    )
    db.session.add(invoice)
    db.session.flush()
    return invoice


def _line(
    invoice: Invoice,
    ingredient: Ingredient,
    quantity: Decimal,
    unit_cost: Decimal,
    line_number: int = 1,
) -> InvoiceLine:
    line = InvoiceLine(
        invoice_id=invoice.id,
        line_number=line_number,
        ingredient_id=ingredient.id,
        quantity=quantity,
        unit_of_measure=ingredient.base_unit,
        unit_cost=unit_cost,
        line_total=(quantity * unit_cost).quantize(Decimal("0.01")),
    )
    db.session.add(line)
    return line


def _two_venue_prices() -> tuple[Ingredient, Ingredient]:
    """Bourbon priced at two venues on different dates; Gin never purchased.

    The newer Bourbon invoice (0.97) is at the *other* venue than the
    older one (0.94) — latest-any-venue is exactly what the helper must
    pick.
    """
    vendor = _vendor()
    venue_a = _venue("Venue A", "VNA")
    venue_b = _venue("Venue B", "VNB")
    bourbon = _ingredient("Bourbon")
    gin = _ingredient("London Dry Gin")
    db.session.flush()

    _line(
        _invoice(venue_a, vendor, END_DATE - timedelta(days=10), "INV-A1"),
        bourbon,
        Decimal("2500"),
        Decimal("0.94"),
    )
    _line(
        _invoice(venue_b, vendor, END_DATE - timedelta(days=2), "INV-B1"),
        bourbon,
        Decimal("1900"),
        Decimal("0.97"),
    )
    db.session.flush()
    return bourbon, gin


# ----------------------------------------------------------------------
# Price-lookup helper
# ----------------------------------------------------------------------


def test_latest_unit_costs_picks_latest_price_across_venues(app):
    with app.app_context():
        bourbon, gin = _two_venue_prices()
        db.session.flush()

        costs = latest_unit_costs(db.session, [bourbon.id, gin.id])

        # Newer invoice wins even though it was booked at a different venue.
        assert costs[bourbon.id] == Decimal("0.9700")
        # Explicit None for never-purchased products — never a silent zero.
        assert costs[gin.id] is None


def test_latest_unit_costs_empty_scope(app):
    with app.app_context():
        assert latest_unit_costs(db.session, []) == {}


def test_product_catalog_flags_unpriced_products(app):
    with app.app_context():
        bourbon, gin = _two_venue_prices()
        db.session.flush()

        catalog = {product.name: product for product in product_catalog(db.session)}

        assert catalog["Bourbon"].latest_unit_cost == Decimal("0.9700")
        assert catalog["Bourbon"].last_purchased_on == END_DATE - timedelta(days=2)
        assert catalog["London Dry Gin"].latest_unit_cost is None


# ----------------------------------------------------------------------
# State machine (ToastItemMap convention)
# ----------------------------------------------------------------------


def test_requisition_state_machine_allows_only_draft_to_submitted(app):
    with app.app_context():
        requisition = Requisition(title="March order")
        db.session.add(requisition)
        db.session.flush()

        assert requisition.status == "draft"
        requisition.transition("submitted")
        assert requisition.status == "submitted"
        assert requisition.submitted_at is not None

        with pytest.raises(ValueError):
            requisition.transition("draft")
        with pytest.raises(ValueError):
            requisition.transition("cancelled")
        assert requisition.status == "submitted"


# ----------------------------------------------------------------------
# Views: create, totals, group-level scope, empty states
# ----------------------------------------------------------------------


def test_create_requisition_renders_decimal_line_totals(client, user, app):
    with app.app_context():
        bourbon, _gin = _two_venue_prices()
        tequila = _ingredient("Tequila Blanco")
        vendor = _vendor()
        venue = _venue("Venue C", "VNC")
        db.session.flush()
        _line(
            _invoice(venue, vendor, END_DATE - timedelta(days=1), "INV-C1"),
            tequila,
            Decimal("2100"),
            Decimal("1.04"),
        )
        db.session.commit()
        bourbon_id, tequila_id = str(bourbon.id), str(tequila.id)

    assert _login(client, user).status_code == 302

    # The form's picker shows products with their latest prices.
    form_page = client.get("/requisitions/new")
    assert form_page.status_code == 200
    assert "Bourbon" in form_page.text
    assert "$0.97" in form_page.text
    assert "no price on record" in form_page.text  # unpriced gin flagged

    response = client.post(
        "/requisitions",
        data={
            "title": "March spirits order",
            "note": "before patio season",
            "ingredient_1": bourbon_id,
            "quantity_1": "100",
            "ingredient_2": tequila_id,
            "quantity_2": "12",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "March spirits order" in response.text
    assert "draft" in response.text
    # Per-line Decimal totals: 100 × 0.97 = 97.00; 12 × 1.04 = 12.48.
    assert "$97.00" in response.text
    assert "$12.48" in response.text
    # Grand total: 97.00 + 12.48 = 109.48.
    assert "$109.48" in response.text

    with app.app_context():
        requisition = db.session.scalars(
            select(Requisition).where(Requisition.title == "March spirits order")
        ).one()
        assert len(requisition.lines) == 2
        assert requisition.lines[0].unit_cost == Decimal("0.9700")


def test_requisition_spans_venues_group_level(client, user, app):
    """One requisition carries products priced at two different venues.

    The model has no venue column — a requisition is a portfolio draft,
    unlike the venue-bound PurchaseOrder.
    """
    with app.app_context():
        bourbon, gin = _two_venue_prices()
        db.session.commit()
        bourbon_id, gin_id = str(bourbon.id), str(gin.id)
        venue_ids = set(db.session.scalars(select(Venue.id)).all())
        assert len(venue_ids) == 2

    assert _login(client, user).status_code == 302
    response = client.post(
        "/requisitions",
        data={
            "title": "Cross-venue order",
            "ingredient_1": bourbon_id,  # latest price from Venue B
            "quantity_1": "500",
            "ingredient_2": gin_id,  # never purchased — must be rejected
            "quantity_2": "10",
        },
        follow_redirects=True,
    )
    assert "no price on record" in response.text

    with app.app_context():
        requisition = db.session.scalars(select(Requisition)).one()
        assert requisition.title == "Cross-venue order"
        # Not venue-bound: no venue column exists to bind it.
        assert not hasattr(requisition, "venue_id")
        # The priced line survives; the unpriced line was dropped, not invented.
        assert [line.ingredient.name for line in requisition.lines] == ["Bourbon"]

        summary = requisition_summary(db.session, requisition.id)
        assert summary is not None
        assert summary.total == Decimal("485.00")  # 500 × 0.97


def test_requisitions_list_empty_state(client, user):
    assert _login(client, user).status_code == 302
    response = client.get("/requisitions")
    assert response.status_code == 200
    assert "No requisitions yet." in response.text


def test_form_empty_state_without_products(client, user):
    assert _login(client, user).status_code == 302
    response = client.get("/requisitions/new")
    assert response.status_code == 200
    assert "No purchasable products yet." in response.text


def test_create_with_no_valid_lines_creates_nothing(client, user, app):
    with app.app_context():
        gin = _ingredient("London Dry Gin")  # never purchased
        db.session.commit()
        gin_id = str(gin.id)

    assert _login(client, user).status_code == 302
    response = client.post(
        "/requisitions",
        data={"title": "Empty order", "ingredient_1": gin_id, "quantity_1": "5"},
        follow_redirects=True,
    )
    assert "no price on record" in response.text
    with app.app_context():
        assert (
            db.session.scalar(
                select(Requisition).where(Requisition.title == "Empty order")
            )
            is None
        )


def test_submit_route_transitions_and_blocks_resubmit(client, user, app):
    with app.app_context():
        bourbon, _gin = _two_venue_prices()
        db.session.commit()
        bourbon_id = str(bourbon.id)

    assert _login(client, user).status_code == 302
    client.post(
        "/requisitions",
        data={"title": "Submit me", "ingredient_1": bourbon_id, "quantity_1": "10"},
    )

    with app.app_context():
        requisition = db.session.scalars(select(Requisition)).one()
        requisition_id = requisition.id

    first = client.post(f"/requisitions/{requisition_id}/submit", follow_redirects=True)
    assert "submitted" in first.text
    with app.app_context():
        requisition = db.session.get(Requisition, requisition_id)
        assert requisition.status == "submitted"
        assert requisition.submitted_at is not None

    # Second submit is a disallowed transition: flashed, not crashed.
    second = client.post(f"/requisitions/{requisition_id}/submit", follow_redirects=True)
    assert "Could not submit requisition" in second.text
