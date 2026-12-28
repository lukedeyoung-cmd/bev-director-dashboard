"""Cross-location requisitions: group-level draft lists priced from invoice history."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.models.base import TimestampMixin
from app.models.catalog import Ingredient


class Requisition(TimestampMixin, db.Model):
    """A portfolio-wide requisition header — deliberately not venue-bound.

    `PurchaseOrder` is venue-bound and means "sent to a vendor"; a
    requisition is the draft that comes before that: a beverage director
    compiles what the whole group needs across venues, priced from R365
    invoice history, and only later decides where each line actually buys.
    Venue binding happens at conversion time, not here.

    State follows the ToastItemMap convention: statuses as class constants,
    an explicit allowed-transition map, and a `transition()` method that
    raises ValueError on a disallowed move so callers (routes flash, tests
    assert) decide how to surface it.
    """

    __tablename__ = "requisitions"

    STATUSES = ("draft", "submitted")
    ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
        "draft": frozenset({"submitted"}),
        "submitted": frozenset(),
    }

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.Enum(*STATUSES, name="requisition_status", native_enum=False),
        nullable=False,
        default="draft",
        index=True,
    )
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="set null")
    )
    submitted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    submitted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="set null")
    )
    note: Mapped[str | None] = mapped_column(sa.String(500))

    lines: Mapped[list["RequisitionLine"]] = relationship(
        back_populates="requisition",
        cascade="all, delete-orphan",
        order_by="RequisitionLine.line_number",
    )

    def transition(self, new_status: str, *, user_id: uuid.UUID | None = None) -> None:
        """Move the requisition to a new status, recording the decision.

        Raises ValueError on an unknown or disallowed status change; the
        caller decides how to surface that (routes flash, tests assert).
        """
        if new_status not in self.STATUSES:
            raise ValueError(f"Unknown requisition status: {new_status!r}")
        allowed = self.ALLOWED_TRANSITIONS.get(self.status, frozenset())
        if new_status not in allowed:
            raise ValueError(f"Cannot move requisition from {self.status!r} to {new_status!r}")
        self.status = new_status
        self.submitted_at = datetime.now(UTC)
        self.submitted_by_user_id = user_id

    def __repr__(self) -> str:  # pragma: no cover — debugging aid only
        return f"<Requisition {self.status} {self.title!r}>"


class RequisitionLine(db.Model):
    """One product on a requisition, priced at the latest invoiced unit cost.

    `unit_cost` is captured when the line is added — invoice history moves
    on, but the draft must total what the director saw when composing it.
    """

    __tablename__ = "requisition_lines"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    requisition_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("requisitions.id", ondelete="cascade"), nullable=False, index=True
    )
    line_number: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    ingredient_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("ingredients.id", ondelete="restrict"), nullable=False, index=True
    )
    quantity: Mapped[Decimal] = mapped_column(sa.Numeric(14, 4), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(sa.Numeric(14, 4), nullable=False)
    unit_of_measure: Mapped[str | None] = mapped_column(sa.String(24))

    requisition: Mapped[Requisition] = relationship(back_populates="lines")
    ingredient: Mapped["Ingredient"] = relationship(lazy="joined")

    def __repr__(self) -> str:  # pragma: no cover — debugging aid only
        return f"<RequisitionLine {self.line_number} qty={self.quantity}>"
