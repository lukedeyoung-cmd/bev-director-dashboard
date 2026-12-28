"""Pure OpenTable reservation parsers: API JSON → daily-cover aggregates.

No DB access, no client access — trivially testable against recorded
fixtures. The reservation field names below follow the documented Sync
API surface and are NOT yet confirmed live (see app/opentable/client.py):
live verification either confirms them or this module is corrected.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

Row = dict[str, Any]

# Reservation statuses that represent guests who will sit / sat. Anything
# else (cancelled, no-show, unconfirmed, unknown) contributes no covers.
# Exact status vocabulary is unverified live; normalize before comparing.
COUNTED_STATUSES = frozenset({"confirmed", "seated", "completed"})


def _normalize_status(value: Any) -> str:
    """Status strings arrive in mixed case/spacing; compare in one canon."""
    return str(value or "").strip().lower().replace(" ", "_").replace("-", "_")


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def _to_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None


def _to_datetime(value: Any) -> datetime | None:
    """ISO-8601 timestamp string (…Z) → aware datetime; None stays None."""
    if value is None or value == "":
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        # The Sync API documents UTC timestamps; a naive value is treated
        # as UTC rather than silently interpreted in the server timezone.
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


@dataclass(frozen=True)
class DailyCoversTotals:
    """One venue-day of aggregated reservation covers."""

    covers: int = 0
    reservations_count: int = 0


def parse_reservation(row: Row) -> dict[str, Any] | None:
    """One reservation row → attributes for aggregation, or None to skip.

    Rows without a usable reservation datetime or party size cannot
    contribute covers and are dropped here, at the boundary, so the
    aggregation stays total.
    """
    party_size = _to_int(row.get("partySize"))
    reservation_datetime = _to_datetime(row.get("reservationDateTime"))
    if party_size is None or party_size <= 0 or reservation_datetime is None:
        return None
    return {
        "reservation_id": _to_str(row.get("id")),
        "restaurant_id": _to_str(row.get("restaurantId")),
        "party_size": party_size,
        "status": _normalize_status(row.get("status")),
        "reservation_datetime": reservation_datetime,
    }


def daily_covers(
    reservations: list[dict[str, Any]], *, timezone_name: str
) -> dict[date, DailyCoversTotals]:
    """Aggregate parsed reservations into per-business-date totals.

    The business date is the reservation's local date in the venue's
    timezone — the same convention the Toast sales ingest uses.
    """
    tz = ZoneInfo(timezone_name)
    totals: dict[date, DailyCoversTotals] = {}
    for reservation in reservations:
        if reservation["status"] not in COUNTED_STATUSES:
            continue
        business_date = reservation["reservation_datetime"].astimezone(tz).date()
        current = totals.get(business_date) or DailyCoversTotals()
        totals[business_date] = DailyCoversTotals(
            covers=current.covers + reservation["party_size"],
            reservations_count=current.reservations_count + 1,
        )
    return totals
