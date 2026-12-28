"""Tests for OpenTable transforms (pure functions, fixture payloads)."""

from datetime import UTC, date, datetime

from app.opentable.transforms import (
    COUNTED_STATUSES,
    daily_covers,
    parse_reservation,
)
from tests.opentable_payloads import RESTAURANT_ID, reservation


def test_parse_reservation_maps_documented_fields():
    parsed = parse_reservation(reservation())
    assert parsed == {
        "reservation_id": "res-0001",
        "restaurant_id": RESTAURANT_ID,
        "party_size": 2,
        "status": "confirmed",
        "reservation_datetime": datetime(2026, 12, 27, 19, 30, tzinfo=UTC),
    }


def test_parse_reservation_normalizes_status():
    assert parse_reservation(reservation(status="Seated"))["status"] == "seated"
    assert parse_reservation(reservation(status="No Show"))["status"] == "no_show"


def test_parse_reservation_drops_unusable_rows():
    # No party size, a zero party, and no reservation datetime: none can
    # contribute covers.
    assert parse_reservation(reservation(party_size=None)) is None
    assert parse_reservation(reservation(party_size=0)) is None
    assert parse_reservation(reservation(date_time=None)) is None


def test_daily_covers_aggregates_by_venue_local_date():
    # 02:00 UTC on Dec 28 is still the evening of Dec 27 in Chicago —
    # a late reservation must land on its business date, not the UTC one.
    parsed = [
        parse_reservation(reservation(reservation_id="r1", party_size=2)),
        parse_reservation(
            reservation(reservation_id="r2", party_size=4, date_time="2026-12-28T02:00:00Z")
        ),
        parse_reservation(
            reservation(reservation_id="r3", party_size=6, date_time="2026-12-28T01:00:00Z")
        ),
    ]
    totals = daily_covers(parsed, timezone_name="America/Chicago")
    assert set(totals) == {date(2026, 12, 27)}
    day = totals[date(2026, 12, 27)]
    assert day.covers == 12
    assert day.reservations_count == 3


def test_daily_covers_excludes_non_counted_statuses():
    parsed = [
        parse_reservation(reservation(reservation_id="r1", party_size=2, status="confirmed")),
        parse_reservation(reservation(reservation_id="r2", party_size=4, status="cancelled")),
        parse_reservation(reservation(reservation_id="r3", party_size=5, status="No Show")),
    ]
    totals = daily_covers(parsed, timezone_name="America/Chicago")
    day = totals[date(2026, 12, 27)]
    assert day.covers == 2
    assert day.reservations_count == 1


def test_daily_covers_empty_without_counted_reservations():
    parsed = [parse_reservation(reservation(status="cancelled"))]
    assert daily_covers(parsed, timezone_name="America/Chicago") == {}


def test_counted_statuses_covers_the_service_lifecycle():
    # Confirmed (future book), seated (in service), completed (closed out)
    # all represent guests; the vocabulary is unverified live and this test
    # documents the current assumption.
    assert {"confirmed", "seated", "completed"} == COUNTED_STATUSES
