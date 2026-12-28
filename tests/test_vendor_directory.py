"""Vendor directory tests: mirror sync upsert, analytics, and both view states."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.analytics.vendor_directory import vendor_directory
from app.extensions import db
from app.models import R365Vendor, Vendor
from app.r365.vendor_sync import sync_vendors_from_mirror


def _mirror(company_id: uuid.UUID, name: str | None) -> R365Vendor:
    return R365Vendor(
        company_id=company_id,
        name=name,
        company_number="V-1",
        api_modified_on=datetime(2026, 12, 1, tzinfo=UTC),
    )


def test_sync_creates_one_vendor_per_mirror_row(app):
    first = uuid.uuid4()
    second = uuid.uuid4()
    db.session.add(_mirror(first, "Chicago Beverage Systems"))
    db.session.add(_mirror(second, "Binny's Wholesale"))
    db.session.commit()

    result = sync_vendors_from_mirror(db.session)

    assert (result.created, result.updated) == (2, 0)
    vendors = db.session.scalars(select(Vendor)).all()
    assert {v.name for v in vendors} == {"Chicago Beverage Systems", "Binny's Wholesale"}
    assert {v.external_ref for v in vendors} == {str(first), str(second)}


def test_sync_rerun_updates_in_place_and_preserves_contacts(app):
    """Idempotent upsert: same external_ref updates, never duplicates, and
    never overwrites Luke-supplied contact data."""
    company_id = uuid.uuid4()
    db.session.add(_mirror(company_id, "Old Name"))
    db.session.commit()
    sync_vendors_from_mirror(db.session)

    vendor = db.session.scalar(select(Vendor).where(Vendor.external_ref == str(company_id)))
    vendor.phone = "773-555-0100"
    vendor.rep_name = "Sam Rivera"
    db.session.commit()

    mirror = db.session.get(R365Vendor, company_id)
    mirror.name = "New Name"
    db.session.commit()

    result = sync_vendors_from_mirror(db.session)

    assert (result.created, result.updated) == (0, 1)
    vendors = db.session.scalars(select(Vendor)).all()
    assert len(vendors) == 1
    assert vendors[0].name == "New Name"
    assert vendors[0].phone == "773-555-0100"
    assert vendors[0].rep_name == "Sam Rivera"


def test_sync_names_mirror_row_without_a_name(app):
    company_id = uuid.uuid4()
    db.session.add(_mirror(company_id, None))
    db.session.commit()

    sync_vendors_from_mirror(db.session)

    vendor = db.session.scalar(select(Vendor).where(Vendor.external_ref == str(company_id)))
    assert vendor.name == f"R365 company {str(company_id)[:8]}"


def test_directory_rows_flag_missing_contact_fields(app):
    vendor = Vendor(name="Chicago Beverage Systems", external_ref=f"t-{uuid.uuid4()}")
    db.session.add(vendor)
    db.session.commit()

    rows = vendor_directory(db.session)

    assert len(rows) == 1
    assert rows[0].missing_fields == ("phone", "email", "address", "rep name", "rep contact")


def test_directory_rows_populated_state_has_no_gaps(app):
    vendor = Vendor(
        name="Chicago Beverage Systems",
        external_ref=f"t-{uuid.uuid4()}",
        phone="773-555-0100",
        email="orders@chicagobev.example",
        address="1000 W Fulton Market, Chicago, IL",
        rep_name="Sam Rivera",
        rep_contact="sam@chicagobev.example",
    )
    db.session.add(vendor)
    db.session.commit()

    rows = vendor_directory(db.session)

    assert rows[0].missing_fields == ()
    assert rows[0].phone == "773-555-0100"
    assert rows[0].rep_contact == "sam@chicagobev.example"


def _login(client, user):
    return client.post(
        "/login",
        data={"email": user.email, "password": "test-password-123"},
        follow_redirects=False,
    )


def test_directory_view_renders_all_mirrored_vendors_with_flagged_gaps(app, client, user):
    """The flagged-gap state: mirrored names render, empty contact cells
    show visible pending badges — never blank-looking complete data."""
    _login(client, user)
    db.session.add(_mirror(uuid.uuid4(), "Chicago Beverage Systems"))
    db.session.add(_mirror(uuid.uuid4(), "Great Lakes Wine and Spirits"))
    db.session.commit()
    sync_vendors_from_mirror(db.session)

    response = client.get("/vendors")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Chicago Beverage Systems" in html
    assert "Great Lakes Wine and Spirits" in html
    assert html.count("pending") >= 10  # 5 flagged fields × 2 vendors
    assert "pending from Luke" in html


def test_directory_view_renders_populated_contacts_without_pending_flags(app, client, user):
    _login(client, user)
    db.session.add(
        Vendor(
            name="Chicago Beverage Systems",
            external_ref=f"t-{uuid.uuid4()}",
            phone="773-555-0100",
            email="orders@chicagobev.example",
            address="1000 W Fulton Market, Chicago, IL",
            rep_name="Sam Rivera",
            rep_contact="sam@chicagobev.example",
        )
    )
    db.session.commit()

    response = client.get("/vendors")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "773-555-0100" in html
    assert "orders@chicagobev.example" in html
    assert "Sam Rivera" in html
    # No pending badges — the static subtitle may still say "pending from Luke",
    # but no cell renders the flagged-gap badge.
    assert "badge-warning" not in html


def test_directory_view_empty_state(app, client, user):
    _login(client, user)

    response = client.get("/vendors")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "No vendors yet" in html


def test_directory_requires_login(client):
    response = client.get("/vendors", follow_redirects=False)
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


@pytest.mark.parametrize(
    "field",
    ["phone", "email", "address", "rep_name", "rep_contact"],
)
def test_vendor_contact_columns_exist(app, field):
    """The migration's columns are live on the model and the table."""
    assert hasattr(Vendor, field)
    assert field in Vendor.__table__.columns
