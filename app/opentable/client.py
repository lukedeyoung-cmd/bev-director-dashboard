"""OpenTable Partner API client: OAuth2 client credentials, bearer cache.

Auth is the flow OpenTable documents publicly (docs.opentable.com, fetched
2026-12-28): POST {auth_base}/api/v2/oauth/token?grant_type=client_credentials
with HTTP Basic auth over the client id/secret; the returned bearer token
accompanies every API request. Token TTLs are short, so the client caches
the token and refreshes proactively, and a 401 triggers exactly one
refresh-and-retry before failing — the same credentials cannot recover
from a real rejection twice.

NOT yet verified live (the spec's standing unknown): the production API
base URL and the reservation-list response shape are configured via env
(OPENTABLE_API_BASE_URL / OPENTABLE_RESERVATIONS_PATH) and encoded in
tests/opentable_payloads.py from the documented Sync API surface. The
first live verification attempt either confirms these or records the
corrections; until then this module ships behind OPENTABLE_ENABLED.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import requests

# Documented production token endpoint host; sandbox is
# https://oauth-pp.opentable.com (docs.opentable.com, 2026-12-28).
DEFAULT_AUTH_BASE_URL = "https://oauth.opentable.com"
DEFAULT_TOKEN_PATH = "/api/v2/oauth/token"
# Sync API surface (unverified live; env-overridable).
DEFAULT_API_BASE_URL = "https://sync-api.prod.extranet.opentable.com/api/v1"
DEFAULT_RESERVATIONS_PATH = "/restaurants/{rid}/reservations/updated"
DEFAULT_REQUESTS_PER_SECOND = 2.0
DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_RETRIES = 5
DEFAULT_PAGE_SIZE = 500
MAX_PAGES = 10_000  # hard stop against a misbehaving paginator


class OpenTableAuthError(RuntimeError):
    """Raised when OpenTable authentication fails or is missing."""


class OpenTableAPIError(RuntimeError):
    """Raised on a non-retryable API error. Carries the HTTP status when known."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class OpenTableClient:
    """Client over the OpenTable Partner API (one org-level credential)."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        auth_base_url: str = DEFAULT_AUTH_BASE_URL,
        api_base_url: str = DEFAULT_API_BASE_URL,
        reservations_path: str = DEFAULT_RESERVATIONS_PATH,
        requests_per_second: float = DEFAULT_REQUESTS_PER_SECOND,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        page_size: int = DEFAULT_PAGE_SIZE,
        session: requests.Session | None = None,
        sleep: Any = time.sleep,
    ) -> None:
        if not client_id or not client_secret:
            raise OpenTableAuthError(
                "OpenTable credentials are required "
                "(OPENTABLE_CLIENT_ID / OPENTABLE_CLIENT_SECRET)"
            )
        self._client_id = client_id
        self._client_secret = client_secret
        self._auth_base_url = auth_base_url.rstrip("/")
        self._api_base_url = api_base_url.rstrip("/")
        self._reservations_path = reservations_path
        self._min_interval = 1.0 / requests_per_second if requests_per_second > 0 else 0.0
        self._timeout = timeout
        self._max_retries = max_retries
        self._page_size = page_size
        self._session = session or requests.Session()
        self._sleep = sleep
        self._last_request_at = 0.0
        self._lock = threading.Lock()
        self._token: str | None = None
        self._token_expires_at = 0.0

    # ------------------------------------------------------------------
    # Token management
    # ------------------------------------------------------------------
    def _fetch_token(self) -> tuple[str, float]:
        """Exchange client credentials for a bearer token.

        Returns (token, expires_at_epoch_seconds). OpenTable documents the
        token response as {access_token, expires_in}; a missing expires_in
        falls back to a conservative 5-minute lifetime so we never hold a
        stale token longer than necessary.
        """
        path = DEFAULT_TOKEN_PATH
        try:
            response = self._session.post(
                f"{self._auth_base_url}{path}",
                params={"grant_type": "client_credentials"},
                auth=(self._client_id, self._client_secret),
                headers={"Accept": "application/json"},
                timeout=self._timeout,
            )
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise OpenTableAPIError(f"POST {path} transport error: {exc}") from exc
        if response.status_code in (400, 401, 403):
            # Body text may name the failure (invalid_client, scope, ...).
            raise OpenTableAuthError(
                f"OpenTable token exchange failed: HTTP {response.status_code}: "
                f"{response.text[:200]}"
            )
        if response.status_code >= 400:
            raise OpenTableAPIError(
                f"POST {path} failed: HTTP {response.status_code}",
                status_code=response.status_code,
            )
        payload = response.json()
        token = payload.get("access_token")
        if not token:
            raise OpenTableAuthError("OpenTable token response carried no access_token")
        expires_in = payload.get("expires_in")
        try:
            ttl = float(expires_in)
        except (TypeError, ValueError):
            ttl = 300.0
        # Refresh 60s before the documented expiry.
        return str(token), time.time() + max(ttl - 60.0, 30.0)

    def _get_token(self) -> str:
        with self._lock:
            if self._token is None or time.time() >= self._token_expires_at:
                self._token, self._token_expires_at = self._fetch_token()
            return self._token

    def _invalidate_token(self) -> None:
        with self._lock:
            self._token = None
            self._token_expires_at = 0.0

    # ------------------------------------------------------------------
    # Requests
    # ------------------------------------------------------------------
    def _throttle(self) -> None:
        if self._min_interval <= 0:
            return
        with self._lock:
            wait = self._min_interval - (time.monotonic() - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
            self._last_request_at = time.monotonic()

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict:
        """GET one API request with the cached bearer token; return parsed JSON.

        A 401 forces one token refresh and retry (the documented path for
        a mid-window token revocation); a second 401 is terminal.
        """
        for token_attempt in range(2):
            self._throttle()
            try:
                response = self._session.get(
                    f"{self._api_base_url}{path}",
                    params=params,
                    headers={
                        "Authorization": f"Bearer {self._get_token()}",
                        "Accept": "application/json",
                    },
                    timeout=self._timeout,
                )
            except (requests.ConnectionError, requests.Timeout) as exc:
                raise OpenTableAPIError(f"GET {path} transport error: {exc}") from exc
            if response.status_code < 400:
                return response.json()
            if response.status_code == 401:
                if token_attempt == 0:
                    self._invalidate_token()
                    continue
                raise OpenTableAuthError(
                    f"OpenTable rejected the credentials for {path} "
                    "(after one token refresh)"
                )
            if response.status_code == 429 or response.status_code >= 500:
                retry_after = response.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    self._sleep(float(retry_after))
                else:
                    self._sleep(min(2.0**token_attempt, 30.0))
                continue
            raise OpenTableAPIError(
                f"GET {path} failed: HTTP {response.status_code}: {response.text[:200]}",
                status_code=response.status_code,
            )
        raise OpenTableAPIError(f"GET {path} failed after retries")

    # ------------------------------------------------------------------
    # Pagination
    # ------------------------------------------------------------------
    @property
    def page_size(self) -> int:
        """Rows requested per page (used by ingestion to batch commits)."""
        return self._page_size

    def iter_reservations(
        self,
        restaurant_id: str,
        *,
        start_utc: datetime,
        end_utc: datetime,
    ) -> Iterator[dict]:
        """Yield every reservation updated in [start_utc, end_utc).

        Offset/limit paging (the Sync API convention); the loop ends on a
        short page or an empty result.
        """
        base_path = self._reservations_path.format(rid=restaurant_id)
        base_params = {
            "lastModified": start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "lastModifiedEnd": end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        for page_index in range(MAX_PAGES):
            page = self.get(
                base_path,
                params={
                    **base_params,
                    "limit": self._page_size,
                    "offset": page_index * self._page_size,
                },
            )
            rows = page.get("reservations", page.get("value"))
            if not isinstance(rows, list):
                raise OpenTableAPIError(
                    f"Unexpected reservations payload type: {type(page).__name__}"
                )
            yield from rows
            if len(rows) < self._page_size:
                return
        raise OpenTableAPIError(f"reservations pagination exceeded {MAX_PAGES} pages")
