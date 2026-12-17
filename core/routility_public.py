"""Isolated, read-only RoUtility transport shared by item and alert feeds."""
import threading

import requests

from core import rate_limits, updates


ORIGIN = "https://routility.io"
ITEMS = ORIGIN + "/api/public/items"
ADS = ORIGIN + "/api/ads/"
SCOPE = ("routility_public",)
USER_AGENT = f"Limdex-Market/{updates.VERSION} (+https://github.com/qinaustin-star/{updates.REPOSITORY})"
_lock = threading.Lock()


class CoolingDown(requests.RequestException):
    """The caller must leave the feed cursor unchanged and try again later."""


def get(*, page=None, fetcher=None):
    """Read one page, checking the shared cooldown before every request."""
    if page is not None and (type(page) is not int or page < 0):
        raise ValueError("Invalid RoUtility page")
    url = ITEMS if page is None else f"{ADS}?page={page}"
    # Serialize admission and response handling. A second reader cannot race
    # past the first reader's Retry-After, even between pages of one scan.
    with _lock:
        if rate_limits.remaining(SCOPE):
            raise CoolingDown("RoUtility public reads cooling down")
        with requests.Session() as session:
            # No .netrc, environment proxy credentials, or cookies carried
            # over from earlier responses or the signed-in posting session.
            session.trust_env = False
            response = (fetcher or session.get)(
                url, headers={"User-Agent": USER_AGENT}, allow_redirects=False,
                timeout=(2, 5) if page is None else 10)
        if response.url != url:
            raise ValueError("Unexpected RoUtility response destination")
        headers = rate_limits.headers_of(getattr(response, "headers", {}))
        challenge = headers.get("cf-mitigated", "").lower() == "challenge"
        delay = rate_limits.retry_after(headers)
        if challenge:
            rate_limits.defer(SCOPE, max(60, delay or 0))
            raise CoolingDown("RoUtility requires an access challenge")
        exhausted = rate_limits.number(headers.get("x-ratelimit-remaining")) == 0
        if delay is None and (response.status_code in (429, 503) or exhausted):
            delay = 60
        if delay is not None:
            rate_limits.defer(SCOPE, max(1, delay))
        return response
