"""Ingest orchestration tests against the test DB (sqlite via conftest)."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.models.reservations import DailyCovers
from app.models.venue import Venue
from app.opentable.ingest import (
    nightly_window,
    sync_all_venues,
    sync_venue_covers,
)
from tests.opentable_payloads import RESTAURANT_ID, RESTAURANT_ID_2, reservation

START = datetime(2026, 12, 20, tzinfo=UTC)
END = datetime(2026, 12, 28, tzinfo=UTC)


class StubOpenTableClient:
    """In-memory stand-in for OpenTableClient with the same surface."""

    def __init__(self, reservations=None, error: Exception | None = None):
        self.reservations = reservations or []
        self.error = error

    def iter_reservations(self, restaurant_id, *, start_utc, end_utc):
        if self.error is not None:
            raise self.error
        return iter(self.reservations)


@pytest.fixture()
def venue(app):
    venue = Venue(name="Dicey's", code="diceys", timezone="America/Chicago", is_active=True)
    db.session.add(venue)
    db.session.commit()
    return venue


def _covers_rows():
    return list(db.session.scalars(sa.select(DailyCovers)).all())


def test_sync_venue_covers_writes_daily_rows(app, venue):
    client = StubOpenTableClient(
        [
            reservation(reservation_id="r1", party_size=2),
            reservation(reservation_id="r2", party_size=4, status="Seated"),
            reservation(reservation_id="r3", party_size=9, status="cancelled"),
        ]
    )
    result = sync_venue_covers(
        db.session, client, venue, RESTAURANT_ID, start_utc=START, end_utc=END
    )
    assert result.rows_seen == 3
    assert result.rows_skipped == 0
    assert result.days_written == 1

    rows = _covers_rows()
    assert len(rows) == 1
    row = rows[0]
    assert row.venue_id == venue.id
    assert row.business_date == datetime(2026, 12, 27, 19, 30, tzinfo=UTC).date()
    assert row.covers == 6
    assert row.reservations_count == 2
    assert row.source == "opentable"
    assert row.source_venue_ref == RESTAURANT_ID


def test_sync_venue_covers_is_idempotent(app, venue):
    client = StubOpenTableClient([reservation(reservation_id="r1", party_size=2)])
    for _ in range(2):
        sync_venue_covers(db.session, client, venue, RESTAURANT_ID, start_utc=START, end_utc=END)
    rows = _covers_rows()
    assert len(rows) == 1
    assert rows[0].covers == 2

    # A corrected feed (party grew) overwrites the day rather than stacking.
    updated = StubOpenTableClient([reservation(reservation_id="r1", party_size=5)])
    sync_venue_covers(db.session, updated, venue, RESTAURANT_ID, start_utc=START, end_utc=END)
    rows = _covers_rows()
    assert len(rows) == 1
    assert rows[0].covers == 5


def test_sync_venue_covers_empty_feed_writes_nothing(app, venue):
    result = sync_venue_covers(
        db.session, StubOpenTableClient([]), venue, RESTAURANT_ID, start_utc=START, end_utc=END
    )
    assert result.days_written == 0
    assert _covers_rows() == []


def test_sync_all_venues_one_failure_never_blocks_the_rest(app, venue):
    other = Venue(name="Parson's", code="parsons", timezone="America/Chicago", is_active=True)
    db.session.add(other)
    db.session.commit()

    class FlakyClient(StubOpenTableClient):
        def iter_reservations(self, restaurant_id, *, start_utc, end_utc):
            if restaurant_id == RESTAURANT_ID_2:
                raise RuntimeError("HTTP 403: scope denied")
            return iter([reservation(reservation_id="r1", party_size=3)])

    outcome = sync_all_venues(
        db.session,
        FlakyClient(),
        {"diceys": RESTAURANT_ID, "parsons": RESTAURANT_ID_2},
        start_utc=START,
        end_utc=END,
    )
    assert outcome.ok is False
    assert RESTAURANT_ID_2 in outcome.failed_venues
    # The healthy venue still synced.
    assert [r.venue_code for r in outcome.results] == ["diceys"]
    assert db.session.scalar(sa.select(sa.func.count(DailyCovers.id))) == 1


def test_sync_all_venues_reports_unmapped_and_unknown_codes(app, venue):
    unrefd = Venue(name="Parson's", code="parsons", timezone="America/Chicago", is_active=True)
    db.session.add(unrefd)
    db.session.commit()

    outcome = sync_all_venues(
        db.session,
        StubOpenTableClient([]),
        {"diceys": RESTAURANT_ID, "ghost": "999999"},
        start_utc=START,
        end_utc=END,
    )
    # "ghost" is configured but no venue carries that code; "parsons" is a
    # real venue with no ref configured. Both are reported, never guessed.
    assert "ghost" in outcome.skipped_venues
    assert "parsons" in outcome.skipped_venues
    assert [r.venue_code for r in outcome.results] == ["diceys"]
    assert outcome.ok


def test_nightly_window_spans_seven_trailing_days():
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    start, end = nightly_window(now_utc=now)
    assert (end - start).days == 7
    assert end == now
