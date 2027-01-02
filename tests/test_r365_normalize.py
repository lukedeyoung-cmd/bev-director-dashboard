"""Normalization tests: recorded R365 payloads → mirror → curated tables.

The mirror is seeded through the same parse transforms the ingest uses, so
the payload fixtures (tests/r365_payloads.py) drive everything offline.
"""

import uuid
from datetime import date
from decimal import Decimal

import pytest

from app.analytics import cost_summary
from app.analytics.periods import Period
from app.extensions import db
from app.models import (
    Ingredient,
    Invoice,
    InvoiceLine,
    PosItem,
    R365Item,
    R365Location,
    R365Transaction,
    R365TransactionDetail,
    R365Vendor,
    Vendor,
)
from app.models.mapping import PosItemIngredientMap
from app.models.sales import DailySales
from app.models.venue import Venue
from app.r365.normalize import ingredient_category, normalize_invoices
from app.r365.transforms import (
    parse_item,
    parse_location,
    parse_transaction,
    parse_transaction_detail,
    parse_vendor,
)
from tests.r365_payloads import (
    DICEY_LOCATION_ID,
    ITEM_KEG_ID,
    TXN_ID,
    company,
    gl_detail,
    item,
    item_detail,
    location,
    transaction,
)

# debit 167.40 over quantity 10 cases.
KEG_UNIT_COST = Decimal("16.7400")
# Invoice total includes the GL-only freight pairing (42.18).
INVOICE_TOTAL = Decimal("209.58")


def _mirror(session):
    """Write the recorded payloads into the raw mirrors (ingest's output)."""
    session.add(R365Location(**parse_location(location())))
    session.add(R365Vendor(**parse_vendor(company())))
    session.add(R365Item(**parse_item(item())))
    session.add(R365Transaction(**parse_transaction(transaction())))
    for payload in (item_detail(), gl_detail()):
        session.add(R365TransactionDetail(**parse_transaction_detail(payload)))
    session.commit()


@pytest.fixture()
def diceys(app):
    venue = Venue(
        name="Dicey's", code="DICEYS", r365_location_ref=DICEY_LOCATION_ID
    )
    db.session.add(venue)
    db.session.commit()
    return venue


def test_normalize_from_recorded_payloads(app, diceys):
    """Mirror rows shaped like the live API normalize into costable invoices."""
    with app.app_context():
        _mirror(db.session)

        result = normalize_invoices(db.session)

        assert result.invoices_created == 1
        assert result.lines_written == 1
        assert result.skipped_transactions == []

        vendor = db.session.query(Vendor).one()
        assert vendor.name == "Chicago Beverage Systems"

        ingredient = db.session.query(Ingredient).one()
        assert ingredient.name == "Guinness Draught 1/2 Keg"
        assert ingredient.category == "beer"  # R365 category2 "Beer"
        assert ingredient.base_unit == "case"  # invoiced UOM, lowercased
        assert ingredient.external_ref == ITEM_KEG_ID

        invoice = db.session.query(Invoice).one()
        assert invoice.venue_id == diceys.id
        assert invoice.external_ref == TXN_ID
        assert invoice.invoice_number == "AP-100241"
        assert invoice.invoice_date == date(2026, 3, 12)
        assert invoice.total == INVOICE_TOTAL

        (line,) = invoice.lines
        assert line.ingredient_id == ingredient.id
        assert line.quantity == Decimal("10.0")
        assert line.unit_cost == KEG_UNIT_COST
        assert line.line_total == Decimal("167.40")
        assert line.unit_of_measure == "case"


def test_normalize_handles_long_unit_of_measure(app, diceys):
    """Real R365 UOM strings exceed the old VARCHAR(24) columns — the observed
    production failure was 'case - 24/bottle (12 oz-fl)' (28 chars)."""
    long_uom = "case - 24/bottle (12 oz-fl)"  # 28 chars, seen live Jan 2027
    assert len(long_uom) > 24

    with app.app_context():
        _mirror(db.session)
        detail = (
            db.session.query(R365TransactionDetail)
            .filter_by(
                transaction_id=uuid.UUID(TXN_ID),
                transaction_detail_id=uuid.UUID(
                    item_detail()["transactionDetailId"]
                ),
            )
            .one()
        )
        detail.unit_of_measure_name = long_uom
        db.session.commit()

        result = normalize_invoices(db.session)

        assert result.invoices_created == 1
        assert result.lines_written == 1
        ingredient = db.session.query(Ingredient).one()
        assert len(ingredient.base_unit) > 24
        (line,) = db.session.query(Invoice).one().lines
        assert len(line.unit_of_measure) > 24
        assert line.unit_of_measure == ingredient.base_unit


def test_normalize_is_idempotent(app, diceys):
    with app.app_context():
        _mirror(db.session)
        first = normalize_invoices(db.session)
        assert first.invoices_created == 1

        second = normalize_invoices(db.session)
        assert second.invoices_created == 0
        assert second.invoices_updated == 1
        assert second.lines_written == 1

        assert db.session.query(Invoice).count() == 1
        assert db.session.query(InvoiceLine).count() == 1
        assert db.session.query(Vendor).count() == 1
        assert db.session.query(Ingredient).count() == 1
        invoice = db.session.query(Invoice).one()
        assert invoice.total == INVOICE_TOTAL


def test_normalize_skips_unmapped_location(app):
    """Transactions in R365 locations no venue claims are skipped, not dropped
    on the floor: the result reports why so the gap can be fixed."""
    with app.app_context():
        venue = Venue(name="Dicey's", code="DICEYS")  # no r365_location_ref
        db.session.add(venue)
        _mirror(db.session)

        result = normalize_invoices(db.session)

        assert result.invoices_created == 0
        assert any("not mapped to a venue" in reason for reason in result.skipped_transactions)


def test_normalize_excludes_non_ap_transactions(app, diceys):
    """Only AP-invoice headers normalize; other mirrored types stay out."""
    with app.app_context():
        db.session.add(
            R365Transaction(
                transaction_id=uuid.UUID(TXN_ID),
                location_id=uuid.UUID(DICEY_LOCATION_ID),
                transaction_date=date(2026, 3, 15),
                transaction_type="Tips Payable",
            )
        )
        db.session.commit()

        result = normalize_invoices(db.session)

        assert result.invoices_created == 0
        assert db.session.query(Invoice).count() == 0


def test_normalize_skips_unmapped_lines(app, diceys):
    """A line whose R365 item is not mirrored cannot be costed: it is skipped
    with a reason while the mirrorable lines still normalize."""
    with app.app_context():
        _mirror(db.session)
        unknown_item_id = "cccc3333-9999-4000-8000-000000000099"
        unknown_item = uuid.UUID(unknown_item_id)
        db.session.add(
            R365TransactionDetail(
                source_row_key=f"{unknown_item_id}|Detail|",
                transaction_detail_id=unknown_item,
                transaction_id=uuid.UUID(TXN_ID),
                item_id=unknown_item,
                debit=Decimal("50"),
                quantity=Decimal("5"),
                unit_of_measure_name="Case",
                row_type="Detail",
            )
        )
        db.session.commit()

        result = normalize_invoices(db.session)

        assert result.invoices_created == 1
        assert len(result.skipped_transactions) == 1
        assert "absent from the Item mirror" in result.skipped_transactions[0]
        invoice = db.session.query(Invoice).one()
        (line,) = invoice.lines
        assert line.ingredient_id == (
            db.session.query(Ingredient).filter_by(external_ref=ITEM_KEG_ID).one().id
        )


def test_normalize_replaces_stale_lines(app, diceys):
    """A re-run after the mirror changes updates lines in place."""
    with app.app_context():
        _mirror(db.session)
        normalize_invoices(db.session)

        # The invoice is corrected upstream: same line, new debit.
        detail = db.session.query(R365TransactionDetail).filter_by(
            transaction_id=uuid.UUID(TXN_ID),
            transaction_detail_id=uuid.UUID(item_detail()["transactionDetailId"]),
        ).one()
        detail.debit = Decimal("200.00")
        db.session.commit()

        normalize_invoices(db.session)

        invoice = db.session.query(Invoice).one()
        (line,) = invoice.lines
        assert line.unit_cost == Decimal("20.0000")
        assert line.line_total == Decimal("200.00")


def test_normalized_costs_feed_cost_summary(app, diceys):
    """End to end: mirror → normalization → Decimal cost KPIs on the venue."""
    with app.app_context():
        pos_item = PosItem(
            venue_id=diceys.id,
            pos_guid="guid-keg-pour",
            name="Guinness Pint",
            item_type="menu_item",
            category="beer",
            unit_price=Decimal("8.00"),
        )
        sale_date = date(2026, 3, 12)
        db.session.add(pos_item)
        db.session.flush()
        db.session.add(
            DailySales(
                venue_id=diceys.id,
                business_date=sale_date,
                pos_item_id=pos_item.id,
                category="beer",
                quantity_sold=Decimal("4"),
                gross_sales=Decimal("32.00"),
                discount_total=Decimal("0.00"),
                net_sales=Decimal("32.00"),
            )
        )
        _mirror(db.session)

        sale_period = Period(start=sale_date, end=sale_date)
        assert cost_summary(db.session, [diceys.id], sale_period) is None

        normalize_invoices(db.session)

        ingredient = db.session.query(Ingredient).one()
        db.session.add(
            PosItemIngredientMap(
                pos_item_id=pos_item.id,
                ingredient_id=ingredient.id,
                quantity=Decimal("0.5"),
                unit="case",
            )
        )
        db.session.commit()

        cost = cost_summary(db.session, [diceys.id], sale_period)
        assert cost is not None
        assert isinstance(cost.actual_cost, Decimal)
        assert cost.actual_cost == Decimal("167.40")
        # 4 pours × 0.5 cases × $16.74/case
        assert isinstance(cost.theoretical_cost, Decimal)
        assert cost.theoretical_cost == Decimal("33.48")


@pytest.mark.parametrize(
    ("category1", "category2", "expected"),
    [
        ("Alcohol", "Beer", "beer"),
        ("Alcohol", "Wine", "wine"),
        ("Alcohol", "Spirits", "spirit"),
        ("Alcohol", "Ready to Drink", "cocktail"),
        ("Beverages", "Soda", "na"),
        ("Grocery", "Simple Syrup", "mixer"),
        ("Produce", "Garnish", "garnish"),
        ("Dry Goods", "Coffee", "coffee"),
        ("Grocery", "Tea", "tea"),
        # Unmapped-but-present categories stay informational, never garbage.
        ("Novelty", "Glassware", "novelty"),
        (None, None, None),
    ],
)
def test_ingredient_category_mapping(category1, category2, expected):
    assert ingredient_category(category1, category2) == expected
