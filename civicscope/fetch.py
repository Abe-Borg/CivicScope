"""A polite HTTP client: identifies itself, obeys robots.txt, paces and backs off."""

from __future__ import annotations

import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from . import __version__
from .connectors.base import SourceBlocked, SourceError

AGENT = "CivicScope"
RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_BYTES = 8_000_000


class PoliteClient:
    def __init__(self, contact: str = "", min_interval: float = 1.0, transport=None, sleep=time.sleep):
        note = f"; {contact}" if contact else ""
        self._http = httpx.Client(
            timeout=httpx.Timeout(45, connect=15), follow_redirects=True, transport=transport,
            headers={"User-Agent": f"{AGENT}/{__version__} (public construction records tracker{note})"})
        self._min_interval = min_interval
        self._sleep = sleep
        self._last: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "PoliteClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def get(self, url: str, *, params: dict | None = None, headers: dict | None = None,
            attempts: int = 3, timeout: float | None = None) -> httpx.Response:
        """GET a permitted URL. Raises SourceBlocked on refusal, SourceError on failure."""
        robots = self._robots_for(url)
        if robots is not None and not robots.can_fetch(AGENT, url):
            raise SourceBlocked(f"robots.txt does not allow {urlsplit(url).path}")
        delay = float((robots.crawl_delay(AGENT) if robots else None) or 0)
        for attempt in range(1, attempts + 1):
            response, problem = self._once(url, params, headers, max(delay, self._min_interval), timeout)
            if response is not None:
                if response.status_code in (401, 403, 451):
                    raise SourceBlocked(f"The publisher refused the request (HTTP {response.status_code})")
                if response.is_success:
                    if len(response.content) > MAX_BYTES:
                        raise SourceError("The response was larger than expected")
                    return response
                problem = f"HTTP {response.status_code}"
                if response.status_code not in RETRY_STATUS:
                    raise SourceError(problem)
            if attempt < attempts:
                self._sleep(_retry_after(response) or 2.0 ** attempt)
        raise SourceError(problem or "No response")

    def _once(self, url, params, headers, interval, timeout=None):
        host = urlsplit(url).netloc
        wait = self._last.get(host, 0) + interval - time.monotonic()
        if wait > 0:
            self._sleep(wait)
        try:
            extra = {"timeout": timeout} if timeout else {}
            return self._http.get(url, params=params, headers=headers, **extra), None
        except httpx.HTTPError as exc:
            return None, f"{type(exc).__name__}: could not reach {host}"
        finally:
            self._last[host] = time.monotonic()

    def _robots_for(self, url: str) -> RobotFileParser | None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            response, problem = self._once(f"{origin}/robots.txt", None, None, 0)
            if response is None or response.status_code >= 500:
                # Unknown rules are not permission.
                raise SourceError(problem or f"robots.txt unavailable (HTTP {response.status_code})")
            parser = None
            if response.is_success:
                parser = RobotFileParser()
                parser.parse(response.text.splitlines())
            self._robots[origin] = parser
        return self._robots[origin]


def _retry_after(response: httpx.Response | None) -> float | None:
    value = response.headers.get("Retry-After", "") if response is not None else ""
    return min(float(value), 120.0) if value.isdigit() else None
