"""Sync the curated Vendor directory from the R365 Company mirror.

Reads every R365Vendor row and upserts Vendor by external_ref (the R365
company GUID) — the same identity key the invoice normalization uses, so
vendors created by normalize_invoices are updated in place here and vice
versa. Only mirror-backed fields (name, external_ref) are written; the
contact and rep fields are Luke-supplied and never touched by the sync.

Re-running is safe: existing rows update their name, new mirror rows
create vendors, and rows Luke may have enriched keep their contact data.
"""

from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.purchasing import R365Vendor, Vendor


@dataclass(frozen=True)
class VendorSyncResult:
    """Counters from one directory sync pass (echoed by the CLI)."""

    created: int = 0
    updated: int = 0


def sync_vendors_from_mirror(session: Session) -> VendorSyncResult:
    """Upsert one Vendor per R365Vendor row, keyed on external_ref."""
    created = 0
    updated = 0
    vendors_by_ref = {
        vendor.external_ref: vendor
        for vendor in session.scalars(sa.select(Vendor)).all()
    }
    for mirror in session.scalars(sa.select(R365Vendor)).all():
        ref = str(mirror.company_id)
        vendor = vendors_by_ref.get(ref)
        if vendor is None:
            session.add(
                Vendor(
                    name=mirror.name or f"R365 company {ref[:8]}",
                    external_ref=ref,
                )
            )
            created += 1
        else:
            if mirror.name:
                vendor.name = mirror.name
            updated += 1
    session.commit()
    return VendorSyncResult(created=created, updated=updated)
