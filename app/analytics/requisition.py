"""Requisition pricing and summaries, as pure analytics functions.

Templates never query: the product picker, price lookups, and requisition
totals all come from these functions. Prices read the normalized
InvoiceLine data written by the R365 normalization (unit cost = debit /
quantity), so a requisition is priced at exactly the cost the costing
layer already trusts — no second price source.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

import sqlalchemy as sa

from app.analytics.metrics import _dec
from app.models.catalog import Ingredient
from app.models.purchasing import Invoice, InvoiceLine
from app.models.requisition import Requisition, RequisitionLine

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_MONEY_QUANTUM = Decimal("0.01")


@dataclass(frozen=True)
class PricedProduct:
    """One purchasable product with its latest invoiced price (or None)."""

    ingredient_id: uuid.UUID
    name: str
    category: str | None
    base_unit: str
    latest_unit_cost: Decimal | None
    last_purchased_on: date | None


@dataclass(frozen=True)
class RequisitionLineView:
    """One requisition line as the detail template renders it."""

    line_number: int
    product_name: str
    quantity: Decimal
    unit_of_measure: str | None
    unit_cost: Decimal
    line_total: Decimal


@dataclass(frozen=True)
class RequisitionSummary:
    """One requisition as the detail template renders it."""

    title: str
    status: str
    note: str | None
    lines: tuple[RequisitionLineView, ...]
    total: Decimal

    @property
    def is_empty(self) -> bool:
        return not self.lines


@dataclass(frozen=True)
class RequisitionOverview:
    """One row of the requisition list page."""

    id: uuid.UUID
    title: str
    status: str
    created_at: date | None
    line_count: int
    total: Decimal


def latest_unit_costs(
    session: Session, ingredient_ids: list[uuid.UUID] | None = None
) -> dict[uuid.UUID, Decimal | None]:
    """Map ingredients to their latest invoiced unit cost across all venues.

    "Latest" is by invoice date, and any location's invoice counts — the
    requisition is group-level, so a price negotiated at one venue is the
    group's best information about that item. Every requested id gets a
    key; a never-purchased product maps to an explicit None, never a
    silent zero that would make the line look free. Unknown ids stay
    absent from the result.
    """
    ids = (
        list(ingredient_ids)
        if ingredient_ids is not None
        else list(session.scalars(sa.select(Ingredient.id)).all())
    )
    if not ids:
        return {}
    newest: dict[uuid.UUID, Decimal] = {}
    rows = session.execute(
        sa.select(InvoiceLine.ingredient_id, InvoiceLine.unit_cost)
        .join(Invoice, Invoice.id == InvoiceLine.invoice_id)
        .where(InvoiceLine.ingredient_id.in_(ids))
        .order_by(Invoice.invoice_date.desc(), InvoiceLine.line_number)
    ).all()
    for ingredient_id, unit_cost in rows:
        if ingredient_id not in newest:  # rows are newest-first
            newest[ingredient_id] = _dec(unit_cost)
    return {ingredient_id: newest.get(ingredient_id) for ingredient_id in ids}


def product_catalog(session: Session) -> list[PricedProduct]:
    """Every active ingredient with its latest price, for the picker.

    Ordered by name; latest cost and last purchase date are None when the
    product has no invoice history yet — the form labels that state
    instead of inventing a price.
    """
    ingredients = list(
        session.scalars(
            sa.select(Ingredient)
            .where(Ingredient.is_active)
            .order_by(Ingredient.name)
        ).all()
    )
    if not ingredients:
        return []
    ids = [ingredient.id for ingredient in ingredients]
    newest_cost: dict[uuid.UUID, Decimal] = {}
    last_purchased: dict[uuid.UUID, date] = {}
    rows = session.execute(
        sa.select(InvoiceLine.ingredient_id, InvoiceLine.unit_cost, Invoice.invoice_date)
        .join(Invoice, Invoice.id == InvoiceLine.invoice_id)
        .where(InvoiceLine.ingredient_id.in_(ids))
        .order_by(Invoice.invoice_date.desc(), InvoiceLine.line_number)
    ).all()
    for ingredient_id, unit_cost, invoice_date in rows:
        if ingredient_id not in newest_cost:  # rows are newest-first
            newest_cost[ingredient_id] = _dec(unit_cost)
            last_purchased[ingredient_id] = invoice_date
    return [
        PricedProduct(
            ingredient_id=ingredient.id,
            name=ingredient.name,
            category=ingredient.category,
            base_unit=ingredient.base_unit,
            latest_unit_cost=newest_cost.get(ingredient.id),
            last_purchased_on=last_purchased.get(ingredient.id),
        )
        for ingredient in ingredients
    ]


def requisition_summary(session: Session, requisition_id: uuid.UUID) -> RequisitionSummary | None:
    """Line views and the grand total for one requisition, or None."""
    requisition = session.get(Requisition, requisition_id)
    if requisition is None:
        return None
    rows = session.execute(
        sa.select(RequisitionLine, Ingredient.name)
        .join(Ingredient, Ingredient.id == RequisitionLine.ingredient_id)
        .where(RequisitionLine.requisition_id == requisition_id)
        .order_by(RequisitionLine.line_number)
    ).all()
    views: list[RequisitionLineView] = []
    total = Decimal("0")
    for line, product_name in rows:
        quantity = _dec(line.quantity)
        unit_cost = _dec(line.unit_cost)
        line_total = (quantity * unit_cost).quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)
        views.append(
            RequisitionLineView(
                line_number=line.line_number,
                product_name=product_name,
                quantity=quantity,
                unit_of_measure=line.unit_of_measure,
                unit_cost=unit_cost,
                line_total=line_total,
            )
        )
        total += line_total
    return RequisitionSummary(
        title=requisition.title,
        status=requisition.status,
        note=requisition.note,
        lines=tuple(views),
        total=total.quantize(_MONEY_QUANTUM),
    )


def requisition_overviews(session: Session) -> list[RequisitionOverview]:
    """Every requisition for the list page, newest first, with totals."""
    requisitions = list(
        session.scalars(sa.select(Requisition).order_by(Requisition.created_at.desc())).all()
    )
    if not requisitions:
        return []
    totals = dict(
        session.execute(
            sa.select(
                RequisitionLine.requisition_id,
                sa.func.count(),
                sa.func.sum(RequisitionLine.quantity * RequisitionLine.unit_cost),
            ).group_by(RequisitionLine.requisition_id)
        ).all()
    )
    overviews = []
    for requisition in requisitions:
        count, raw_total = totals.get(requisition.id, (0, None))
        total = _dec(raw_total) if raw_total is not None else Decimal("0")
        overviews.append(
            RequisitionOverview(
                id=requisition.id,
                title=requisition.title,
                status=requisition.status,
                created_at=requisition.created_at.date() if requisition.created_at else None,
                line_count=count,
                total=total.quantize(_MONEY_QUANTUM),
            )
        )
    return overviews
