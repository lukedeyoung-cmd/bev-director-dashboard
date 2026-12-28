"""Shared OpenTable payload fixtures, shaped like the documented Sync API.

NOT recorded from a live tenant — the production surface is unverified
(see app/opentable/client.py). The first live verification attempt either
confirms these shapes or this file is corrected alongside the transforms.
"""

RESTAURANT_ID = "118427"
RESTAURANT_ID_2 = "118428"


def token(access_token="test-access-token", expires_in=3600, **overrides):
    payload = {"access_token": access_token, "expires_in": expires_in, "token_type": "bearer"}
    payload.update(overrides)
    return payload


def reservation(
    reservation_id="res-0001",
    restaurant_id=RESTAURANT_ID,
    party_size=2,
    status="confirmed",
    date_time="2026-12-27T19:30:00Z",
    **overrides,
):
    payload = {
        "id": reservation_id,
        "restaurantId": restaurant_id,
        "partySize": party_size,
        "status": status,
        "reservationDateTime": date_time,
    }
    payload.update(overrides)
    return payload


def reservations_page(rows):
    """One page of the offset/limit reservation list."""
    return {"reservations": rows}
