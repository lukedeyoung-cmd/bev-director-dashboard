"""Vendor directory analytics: one frozen row per curated vendor.

Pure function over the session, per the analytics convention — the
template renders from these dataclasses and never queries. Contact and
rep fields are Luke-supplied; each row reports which of them are still
missing so the UI can flag the gaps instead of rendering blank-looking
complete data.
"""

from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.purchasing import Vendor

# The Luke-supplied fields, in directory display order.
CONTACT_FIELDS = ("phone", "email", "address", "rep_name", "rep_contact")

_FIELD_LABELS = {
    "phone": "phone",
    "email": "email",
    "address": "address",
    "rep_name": "rep name",
    "rep_contact": "rep contact",
}


@dataclass(frozen=True)
class VendorDirectoryRow:
    """One directory row: mirror-backed identity plus flagged contact gaps."""

    id: str
    name: str
    phone: str | None
    email: str | None
    address: str | None
    rep_name: str | None
    rep_contact: str | None
    missing_fields: tuple[str, ...] = field(default_factory=tuple)


def vendor_directory(session: Session) -> list[VendorDirectoryRow]:
    """Every curated vendor, alphabetical, with missing contact fields named."""
    rows = session.scalars(sa.select(Vendor).order_by(Vendor.name)).all()
    return [
        VendorDirectoryRow(
            id=str(vendor.id),
            name=vendor.name,
            phone=vendor.phone,
            email=vendor.email,
            address=vendor.address,
            rep_name=vendor.rep_name,
            rep_contact=vendor.rep_contact,
            missing_fields=tuple(
                _FIELD_LABELS[name] for name in CONTACT_FIELDS if not getattr(vendor, name)
            ),
        )
        for vendor in rows
    ]
