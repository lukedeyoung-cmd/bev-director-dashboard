"""Requisition UI: group-level draft lists priced from R365 invoice history.

Same shape as the mapping review UI: server-rendered list, create form
with a product picker, and a state-machine action (submit) that flashes on
a disallowed move instead of failing silently. All routes are
login-protected and CSRF-checked.
"""

import uuid
from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.analytics.requisition import (
    product_catalog,
    requisition_overviews,
    requisition_summary,
)
from app.extensions import db
from app.models.requisition import Requisition, RequisitionLine

requisition_bp = Blueprint("requisition", __name__)

# Server-rendered create form: this many line slots per page. Depth beats
# exhaustiveness for a review form (same call as the mapping search limit).
FORM_LINE_SLOTS = 6


@requisition_bp.get("/requisitions")
@login_required
def index():
    """Requisition list: every draft and submitted order, newest first."""
    return render_template(
        "requisitions.html",
        title="Requisitions",
        requisitions=requisition_overviews(db.session),
    )


@requisition_bp.get("/requisitions/new")
@login_required
def new_requisition():
    """Create form: line slots with a priced product picker per line."""
    catalog = product_catalog(db.session)
    return render_template(
        "requisition_form.html",
        title="New requisition",
        catalog=catalog,
        line_slots=range(1, FORM_LINE_SLOTS + 1),
    )


@requisition_bp.post("/requisitions")
@login_required
def create():
    """Create a draft requisition from the form's filled line slots.

    Prices are never taken from the form: each line is priced server-side
    at its latest invoiced unit cost, so what the draft totals is exactly
    what invoice history supports. A line whose product has no purchase
    history (or an invalid quantity) is named in a flash and dropped; a
    form with no valid lines creates nothing.
    """
    title = request.form.get("title", "").strip()
    note = request.form.get("note", "").strip() or None
    if not title:
        flash("Give the requisition a title.", "error")
        return redirect(url_for("requisition.new_requisition"))

    catalog = product_catalog(db.session)
    products_by_id = {product.ingredient_id: product for product in catalog}
    lines: list[RequisitionLine] = []
    skipped: list[str] = []
    for slot in range(1, FORM_LINE_SLOTS + 1):
        ingredient_id = _uuid_or_none(request.form.get(f"ingredient_{slot}"))
        if ingredient_id is None:
            continue  # unused slot
        if ingredient_id not in products_by_id:
            skipped.append(f"line {slot}: unknown product")
            continue
        quantity = _quantity_or_none(request.form.get(f"quantity_{slot}"))
        if quantity is None:
            skipped.append(f"line {slot}: quantity must be a positive number")
            continue
        product = products_by_id[ingredient_id]
        if product.latest_unit_cost is None:
            skipped.append(f"line {slot}: {product.name} has no price on record")
            continue
        lines.append(
            RequisitionLine(
                line_number=len(lines) + 1,
                ingredient_id=ingredient_id,
                quantity=quantity,
                unit_cost=product.latest_unit_cost,
                unit_of_measure=product.base_unit,
            )
        )

    if not lines:
        for reason in skipped:
            flash(reason, "error")
        if not skipped:
            flash("Add at least one product line.", "error")
        return redirect(url_for("requisition.new_requisition"))

    requisition = Requisition(
        title=title,
        note=note,
        requested_by_user_id=current_user.id,
        lines=lines,
    )
    db.session.add(requisition)
    db.session.commit()
    for reason in skipped:
        flash(reason, "error")
    flash(f"Requisition “{title}” created as a draft.", "success")
    return redirect(url_for("requisition.detail", requisition_id=requisition.id))


@requisition_bp.get("/requisitions/<uuid:requisition_id>")
@login_required
def detail(requisition_id: uuid.UUID):
    """One requisition: priced lines, grand total, and the submit action."""
    summary = requisition_summary(db.session, requisition_id)
    if summary is None:
        abort(404)
    return render_template(
        "requisition_detail.html",
        title=summary.title,
        summary=summary,
        requisition_id=requisition_id,
    )


@requisition_bp.post("/requisitions/<uuid:requisition_id>/submit")
@login_required
def submit(requisition_id: uuid.UUID):
    """Draft → submitted, via the model's transition map."""
    requisition = db.session.get(Requisition, requisition_id)
    if requisition is None:
        abort(404)
    try:
        requisition.transition("submitted", user_id=current_user.id)
        db.session.commit()
        flash(f"Requisition “{requisition.title}” submitted.", "success")
    except ValueError as exc:
        db.session.rollback()
        flash(f"Could not submit requisition: {exc}", "error")
    return redirect(url_for("requisition.detail", requisition_id=requisition.id))


def _quantity_or_none(raw: str | None) -> Decimal | None:
    """A positive quantity from the form, or None (invalid input)."""
    if raw is None or not raw.strip():
        return None
    try:
        quantity = Decimal(raw.strip())
    except InvalidOperation:
        return None
    return quantity if quantity > 0 else None


def _uuid_or_none(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None
