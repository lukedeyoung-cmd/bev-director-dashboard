"""Normalize mirrored R365 AP invoices into the curated purchasing tables.

Reads the verbatim R365 mirror (R365Transaction / R365TransactionDetail /
R365Vendor / R365Item) and upserts Vendor / Ingredient / Invoice /
InvoiceLine — the schema `cost_summary` reads. Pure data flow, no OData
access: everything works offline against whatever the mirror holds.

Unit cost derives per the R365TransactionDetail model comment: debit is
the extended cost of the invoiced quantity, so unit_cost = debit / quantity.

Identity and idempotency:
- Vendor.external_ref = R365 company GUID; Ingredient.external_ref = R365
  item GUID; Invoice.external_ref = R365 transaction GUID. Re-running
  updates these rows in place instead of duplicating them.
- Item-bearing Detail rows are grouped by transactionDetailId (GL splits of
  one physical line share the id); an invoice's lines are replaced wholesale
  on re-run, so line numbering (sorted detail id) stays stable.

Mirror rows that cannot yet form a complete invoice (unmapped location, no
vendor on the header, item missing from the Item mirror) are skipped and
reported — never partially written — so a re-run after the gap closes
heals the data without manual cleanup.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.catalog import Ingredient
from app.models.purchasing import (
    Invoice,
    InvoiceLine,
    R365Item,
    R365Transaction,
    R365TransactionDetail,
    Vendor,
)
from app.models.venue import Venue
from app.r365.transforms import DETAIL_ROW_TYPE, PURCHASE_TRANSACTION_TYPE

_UNIT_COST_QUANTUM = Decimal("0.0001")
_MONEY_QUANTUM = Decimal("0.01")

# R365 category keywords → Ingredient cost vocabulary (INGREDIENT_COST_CATEGORIES
# in app/analytics/metrics.py). First keyword hit wins. The live tenant files
# beverage purchases under category2 values like Beer, Wine, Spirits (probed
# 2026-11).
_CATEGORY_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("beer", "ale", "lager", "cider"), "beer"),
    (("wine",), "wine"),
    (("spirit", "liquor", "whisk", "vodka", "rum", "tequila", "gin"), "spirit"),
    (("cocktail", "ready to drink", "rtd"), "cocktail"),
    (("non alcohol", "non-alcohol", "soda", "water", "juice"), "na"),
    (("mixer", "syrup", "bitters", "puree"), "mixer"),
    (("garnish",), "garnish"),
    (("coffee", "cold brew"), "coffee"),
    (("tea",), "tea"),
)


def ingredient_category(category1: str | None, category2: str | None) -> str | None:
    """Map R365 item categories onto the ingredient cost vocabulary.

    Returns a bucket like "beer"/"wine"/"spirit", or the lowercased raw
    category1 when nothing matches (kept for display, excluded from COGS
    sums), or None when the item has no category at all.
    """
    for text in (category2, category1):
        if not text:
            continue
        lowered = text.lower()
        for keywords, bucket in _CATEGORY_KEYWORDS:
            if any(keyword in lowered for keyword in keywords):
                return bucket
    return category1.lower() if category1 else None


@dataclass
class NormalizeResult:
    """Counters from one normalization pass (echoed by the CLI)."""

    vendors_created: int = 0
    vendors_updated: int = 0
    ingredients_created: int = 0
    ingredients_updated: int = 0
    invoices_created: int = 0
    invoices_updated: int = 0
    lines_written: int = 0
    skipped_transactions: list[str] = field(default_factory=list)


class _LineGroup:
    """Accumulates the Detail rows of one physical purchase line."""

    def __init__(self) -> None:
        self.debit = Decimal("0")
        self.quantity = Decimal("0")
        self.item_id: uuid.UUID | None = None
        self.unit_of_measure: str | None = None

    def add(self, row: R365TransactionDetail) -> None:
        self.debit += row.debit or Decimal("0")
        self.quantity += row.quantity or Decimal("0")
        if self.item_id is None:
            self.item_id = row.item_id
        if row.unit_of_measure_name:
            self.unit_of_measure = row.unit_of_measure_name

    @property
    def unit_cost(self) -> Decimal:
        return (self.debit / self.quantity).quantize(
            _UNIT_COST_QUANTUM, rounding=ROUND_HALF_UP
        )

    @property
    def line_total(self) -> Decimal:
        return self.debit.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class _LineRow:
    """One planned InvoiceLine, with its ingredient lookup key."""

    line_number: int
    item_id: uuid.UUID
    quantity: Decimal
    unit_of_measure: str
    unit_cost: Decimal
    line_total: Decimal


def _group_detail_rows(
    session: Session, ap_ids: list[uuid.UUID]
) -> dict[tuple[uuid.UUID, uuid.UUID], _LineGroup]:
    """Group item-bearing Detail rows by (transaction, physical line).

    GL-only pairings (freight, tax — Detail rows without an item) are
    excluded: they belong to the invoice header total, not to a purchase
    line.
    """
    groups: dict[tuple[uuid.UUID, uuid.UUID], _LineGroup] = {}
    if not ap_ids:
        return groups
    rows = session.scalars(
        sa.select(R365TransactionDetail).where(
            R365TransactionDetail.row_type == DETAIL_ROW_TYPE,
            R365TransactionDetail.item_id.is_not(None),
            R365TransactionDetail.transaction_id.in_(ap_ids),
        )
    ).all()
    for row in rows:
        key = (row.transaction_id, row.transaction_detail_id)
        groups.setdefault(key, _LineGroup()).add(row)
    return groups


def _gl_only_debits(session: Session, ap_ids: list[uuid.UUID]) -> dict[uuid.UUID, Decimal]:
    """Per-transaction debit total of GL-only Detail rows (freight, tax, ...)."""
    if not ap_ids:
        return {}
    rows = session.execute(
        sa.select(
            R365TransactionDetail.transaction_id,
            sa.func.coalesce(sa.func.sum(R365TransactionDetail.debit), Decimal("0")),
        )
        .where(
            R365TransactionDetail.row_type == DETAIL_ROW_TYPE,
            R365TransactionDetail.item_id.is_(None),
            R365TransactionDetail.transaction_id.in_(ap_ids),
        )
        .group_by(R365TransactionDetail.transaction_id)
    ).all()
    return {transaction_id: Decimal(str(total)) for transaction_id, total in rows}


def _build_line_rows(
    transaction: R365Transaction,
    groups: dict[tuple[uuid.UUID, uuid.UUID], _LineGroup],
    items_by_id: dict[uuid.UUID, R365Item],
    result: NormalizeResult,
) -> list[_LineRow]:
    """Plan the invoice's lines from the mirror; reports skipped lines.

    Lines whose item is missing from the Item mirror, or whose debit or
    quantity nets to zero (cannot yield a unit cost), are dropped with a
    skip reason instead of writing garbage.
    """
    label = transaction.transaction_number or str(transaction.transaction_id)
    rows: list[_LineRow] = []
    transaction_groups = sorted(
        (
            (detail_id, group)
            for (txn_id, detail_id), group in groups.items()
            if txn_id == transaction.transaction_id
        ),
        key=lambda pair: str(pair[0]),
    )
    for line_number, (detail_id, group) in enumerate(transaction_groups, start=1):
        if group.quantity == 0 or group.debit == 0:
            result.skipped_transactions.append(
                f"{label}: line {detail_id} has zero quantity or debit"
            )
            continue
        if group.item_id is None or group.item_id not in items_by_id:
            result.skipped_transactions.append(
                f"{label}: line {detail_id} references an item absent from the Item mirror"
            )
            continue
        rows.append(
            _LineRow(
                line_number=line_number,
                item_id=group.item_id,
                quantity=group.quantity,
                unit_of_measure=(group.unit_of_measure or "each").lower(),
                unit_cost=group.unit_cost,
                line_total=group.line_total,
            )
        )
    return rows


def _skip_reason(
    transaction: R365Transaction,
    venues_by_ref: dict[str, Venue],
    groups: dict[tuple[uuid.UUID, uuid.UUID], _LineGroup],
) -> str | None:
    label = transaction.transaction_number or str(transaction.transaction_id)
    if transaction.transaction_date is None:
        return f"{label}: no transaction date"
    if transaction.location_id is None or str(transaction.location_id) not in venues_by_ref:
        return f"{label}: location {transaction.location_id} is not mapped to a venue"
    if transaction.company_id is None:
        return f"{label}: no vendor (companyId) on the header"
    if not any(txn_id == transaction.transaction_id for txn_id, _ in groups):
        return f"{label}: no item-bearing Detail rows in the mirror"
    return None


def _upsert_vendor(
    session: Session, company_id: uuid.UUID, name: str | None, result: NormalizeResult
) -> Vendor:
    ref = str(company_id)
    vendor = session.scalar(sa.select(Vendor).where(Vendor.external_ref == ref))
    if vendor is None:
        vendor = Vendor(name=name or f"R365 company {ref[:8]}", external_ref=ref)
        session.add(vendor)
        result.vendors_created += 1
    else:
        if name:
            vendor.name = name
        result.vendors_updated += 1
    session.flush()
    return vendor


def _upsert_ingredient(
    session: Session,
    item_id: uuid.UUID,
    item: R365Item,
    unit_of_measure: str,
    result: NormalizeResult,
) -> Ingredient:
    ref = str(item_id)
    ingredient = session.scalar(sa.select(Ingredient).where(Ingredient.external_ref == ref))
    name = item.name or f"R365 item {ref[:8]}"
    category = ingredient_category(item.category1, item.category2)
    if ingredient is None:
        ingredient = Ingredient(
            name=name, category=category, base_unit=unit_of_measure, external_ref=ref
        )
        session.add(ingredient)
        result.ingredients_created += 1
    else:
        ingredient.name = name
        ingredient.category = category
        # The invoiced unit is the only unit the costing layer understands;
        # keep the base unit in step with what actually arrives.
        ingredient.base_unit = unit_of_measure
        result.ingredients_updated += 1
    session.flush()
    return ingredient


def _upsert_invoice(
    session: Session,
    transaction: R365Transaction,
    venue: Venue,
    vendor: Vendor,
    lines: list[tuple[_LineRow, Ingredient]],
    gl_total: Decimal,
    result: NormalizeResult,
) -> Invoice:
    invoice = session.scalar(
        sa.select(Invoice).where(Invoice.external_ref == str(transaction.transaction_id))
    )
    created = invoice is None
    if created:
        invoice = Invoice(
            venue_id=venue.id,
            vendor_id=vendor.id,
            invoice_number=transaction.transaction_number or f"R365-{transaction.transaction_id}",
            invoice_date=transaction.transaction_date,
            external_ref=str(transaction.transaction_id),
        )
        session.add(invoice)
    else:
        invoice.invoice_number = transaction.transaction_number or invoice.invoice_number
        invoice.invoice_date = transaction.transaction_date
    invoice.lines.clear()
    session.flush()
    for row, ingredient in lines:
        invoice.lines.append(
            InvoiceLine(
                line_number=row.line_number,
                ingredient_id=ingredient.id,
                quantity=row.quantity,
                unit_of_measure=row.unit_of_measure,
                unit_cost=row.unit_cost,
                line_total=row.line_total,
            )
        )
    result.lines_written += len(lines)
    # Header total carries every Detail-row debit (item lines + GL-only
    # freight/tax pairings), matching the real invoice; cost KPIs sum the
    # item lines only.
    item_total = sum((row.line_total for row, _ in lines), Decimal("0"))
    invoice.total = (item_total + gl_total).quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)
    if created:
        result.invoices_created += 1
    else:
        result.invoices_updated += 1
    return invoice


def normalize_invoices(session: Session) -> NormalizeResult:
    """Upsert mirrored AP invoices into Vendor/Ingredient/Invoice/InvoiceLine."""
    result = NormalizeResult()

    # R365 location GUID (string form) → Venue: the R365→Venue row mapping,
    # configured per venue like pos_venue_ref.
    venues_by_ref = {
        venue.r365_location_ref: venue
        for venue in session.scalars(
            sa.select(Venue).where(Venue.r365_location_ref.is_not(None))
        )
    }

    transactions = session.scalars(
        sa.select(R365Transaction).where(
            R365Transaction.transaction_type == PURCHASE_TRANSACTION_TYPE
        )
    ).all()
    ap_ids = [t.transaction_id for t in transactions]
    groups = _group_detail_rows(session, ap_ids)
    gl_totals = _gl_only_debits(session, ap_ids)
    items_by_id = {item.item_id: item for item in session.scalars(sa.select(R365Item))}

    for transaction in transactions:
        skip = _skip_reason(transaction, venues_by_ref, groups)
        if skip is not None:
            result.skipped_transactions.append(skip)
            continue
        line_rows = _build_line_rows(transaction, groups, items_by_id, result)
        if not line_rows:
            result.skipped_transactions.append(
                f"{transaction.transaction_number or transaction.transaction_id}: "
                "no costable item lines"
            )
            continue

        vendor = _upsert_vendor(session, transaction.company_id, transaction.name, result)
        lines = [
            (row, _upsert_ingredient(session, row.item_id, items_by_id[row.item_id],
                                     row.unit_of_measure, result))
            for row in line_rows
        ]
        venue = venues_by_ref[str(transaction.location_id)]
        _upsert_invoice(
            session,
            transaction,
            venue,
            vendor,
            lines,
            gl_totals.get(transaction.transaction_id, Decimal("0")),
            result,
        )
        session.flush()

    session.commit()
    return result
