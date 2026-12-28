"""Tests for the OpenTable HTTP client (FakeSession — no network)."""

from datetime import UTC, datetime

import pytest

from app.opentable.client import (
    OpenTableAPIError,
    OpenTableAuthError,
    OpenTableClient,
)

API_BASE = "https://sync-api.test/api/v1"
AUTH_BASE = "https://oauth.test"

START = datetime(2026, 12, 20, tzinfo=UTC)
END = datetime(2026, 12, 28, tzinfo=UTC)


class FakeResponse:
    def __init__(self, payload=None, status_code=200, headers=None, text="body"):
        self.payload = payload or {}
        self.status_code = status_code
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self.payload


class FakeSession:
    """Records requests; replays a queue of responses (post then get)."""

    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.requests: list[dict] = []

    def post(self, url, params=None, auth=None, headers=None, timeout=None):
        self.requests.append(
            {"method": "post", "url": url, "params": dict(params or {}), "auth": auth}
        )
        return self._next()

    def get(self, url, params=None, headers=None, timeout=None):
        self.requests.append(
            {
                "method": "get",
                "url": url,
                "params": dict(params or {}),
                "headers": dict(headers or {}),
            }
        )
        return self._next()

    def _next(self):
        item = self.responses.pop(0) if self.responses else FakeResponse()
        if isinstance(item, Exception):
            raise item
        return item


def make_client(session, **overrides):
    sleeps: list[float] = []

    def record_sleep(seconds):
        sleeps.append(seconds)

    kwargs = {
        "client_id": "cid",
        "client_secret": "csecret",
        "auth_base_url": AUTH_BASE,
        "api_base_url": API_BASE,
        "requests_per_second": 0,  # no throttle waits in tests
        "session": session,
        "sleep": record_sleep,
        **overrides,
    }
    return OpenTableClient(**kwargs), session, sleeps


def test_requires_credentials():
    with pytest.raises(OpenTableAuthError):
        make_client(FakeSession(), client_id="")
    with pytest.raises(OpenTableAuthError):
        make_client(FakeSession(), client_secret="")


def test_token_exchange_sends_basic_auth_and_grant_type():
    session = FakeSession([FakeResponse({"access_token": "tok", "expires_in": 3600})])
    client, _, _ = make_client(session)
    client._get_token()
    req = session.requests[0]
    assert req["url"] == f"{AUTH_BASE}/api/v2/oauth/token"
    assert req["params"]["grant_type"] == "client_credentials"
    assert req["auth"] == ("cid", "csecret")


def test_get_carries_bearer_token():
    session = FakeSession(
        [
            FakeResponse({"access_token": "tok", "expires_in": 3600}),
            FakeResponse({"reservations": []}),
        ]
    )
    client, _, _ = make_client(session)
    client.get("/restaurants/118427/reservations/updated")
    req = session.requests[1]
    assert req["url"].startswith(f"{API_BASE}/restaurants/118427/reservations/updated")
    assert req["headers"]["Authorization"] == "Bearer tok"


def test_get_refreshes_token_once_on_401_then_auth_error():
    session = FakeSession(
        [
            FakeResponse({"access_token": "tok1", "expires_in": 3600}),
            FakeResponse(status_code=401),
            FakeResponse({"access_token": "tok2", "expires_in": 3600}),
            FakeResponse(status_code=401),
        ]
    )
    client, _, _ = make_client(session)
    with pytest.raises(OpenTableAuthError):
        client.get("/restaurants/118427/reservations/updated")
    # Exactly one refresh attempt between the two 401s.
    token_posts = [r for r in session.requests if r["method"] == "post"]
    assert len(token_posts) == 2


def test_get_retries_5xx_then_succeeds():
    session = FakeSession(
        [
            FakeResponse({"access_token": "tok", "expires_in": 3600}),
            FakeResponse(status_code=500),
            FakeResponse({"reservations": [{"id": "r1"}]}),
        ]
    )
    client, _, sleeps = make_client(session)
    payload = client.get("/restaurants/118427/reservations/updated")
    assert payload == {"reservations": [{"id": "r1"}]}
    assert len(sleeps) == 1  # one backoff sleep for the 500


def test_get_does_not_retry_404():
    session = FakeSession(
        [
            FakeResponse({"access_token": "tok", "expires_in": 3600}),
            FakeResponse(status_code=404, text="nope"),
        ]
    )
    client, _, _ = make_client(session)
    with pytest.raises(OpenTableAPIError) as excinfo:
        client.get("/restaurants/118427/reservations/updated")
    assert excinfo.value.status_code == 404


def test_iter_reservations_paginates_until_short_page():
    full_page = [{"id": f"r{n}"} for n in range(3)]
    session = FakeSession(
        [
            FakeResponse({"access_token": "tok", "expires_in": 3600}),
            FakeResponse({"reservations": full_page}),
            FakeResponse({"reservations": [{"id": "r9"}]}),
        ]
    )
    client, _, _ = make_client(session, page_size=3)
    rows = list(client.iter_reservations("118427", start_utc=START, end_utc=END))
    assert rows == full_page + [{"id": "r9"}]
    gets = [r for r in session.requests if r["method"] == "get"]
    assert [r["params"]["offset"] for r in gets] == [0, 3]
    assert gets[0]["params"]["lastModified"] == "2026-12-20T00:00:00Z"


def test_iter_reservations_rejects_unexpected_payload():
    session = FakeSession(
        [
            FakeResponse({"access_token": "tok", "expires_in": 3600}),
            FakeResponse({"unexpected": True}),
        ]
    )
    client, _, _ = make_client(session)
    with pytest.raises(OpenTableAPIError):
        list(client.iter_reservations("118427", start_utc=START, end_utc=END))
