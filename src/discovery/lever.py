"""Client for Lever's public Postings API (read-only, no authentication).

https://github.com/lever/postings-api

Endpoint used (GET only): ``/v0/postings/{site}?mode=json&limit=N&skip=M``, a JSON list of a company's
published postings, each with its description. Because that one list already carries everything the discovery
service needs, ``get_job`` is answered from what ``list_jobs`` just read: there is no second request per job.

The client never touches SQLite, the web API, or any file. All failures surface as ``LeverError`` (or its
``LeverNotFoundError`` subclass) so a caller can skip one bad site and carry on. There are deliberately no
automatic retries. Nothing is invented: Lever does not name the company (the site identifier is used), and a
location, salary, workplace type, employment type or date it does not give stays unknown.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from src.discovery.filters import (
    LocationVerdict,
    ReviewFlag,
    SalaryRange,
    classify_location,
    parse_salary_text,
)
from src.discovery.greenhouse import html_to_text
from src.discovery.models import (
    BoardListing,
    DiscoveredJob,
    JobListing,
    SourceError,
    SourceNotFoundError,
    format_salary,
    location_text,
)

SOURCE = "lever"
BASE_URL = "https://api.lever.co/v0/postings"
USER_AGENT = "local-job-agent/0.1 (personal, non-commercial job search tool)"
DEFAULT_TIMEOUT = 20.0
#: Postings asked for per request, and the most pages read for one site (a guard against a loop, not a quota).
PAGE_SIZE = 100
MAX_PAGES = 50

logger = logging.getLogger(__name__)

#: A Lever site name: the slug in ``jobs.lever.co/<site>``.
SITE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_POSTING_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")


class LeverError(SourceError):
    """A request failed or returned something unusable."""


class LeverNotFoundError(LeverError, SourceNotFoundError):
    """HTTP 404: there is no Lever site with that name (or it is hosted on Lever's EU instance)."""


# ------------------------------------------------------------------ value helpers


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _posting_id(value: object) -> str | None:
    text = _text(value)
    return text if text and _POSTING_ID.match(text) else None


def _http_url(value: object) -> str | None:
    text = _text(value)
    return text if text and re.match(r"^https?://[^\s/]+", text, re.I) else None


def _created_at(value: object) -> str | None:
    """Lever's ``createdAt`` (milliseconds since the epoch) -> UTC ISO-8601, or None if it is not a plausible one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


_WORKPLACE_TYPES = {"remote", "hybrid", "onsite"}


def _workplace_type(value: object) -> str | None:
    """``remote`` / ``hybrid`` / ``onsite`` as Lever states them; ``unspecified`` and anything else stay unknown."""
    text = (_text(value) or "").lower().replace("-", "").replace(" ", "")
    return text if text in _WORKPLACE_TYPES else None


def _locations(raw: dict[str, Any]) -> tuple[str | None, tuple[str, ...]]:
    """The posting's location and its other locations, conservatively: only what Lever lists, de-duplicated."""
    categories = raw.get("categories") if isinstance(raw.get("categories"), dict) else {}
    location = _text(categories.get("location"))
    extra = categories.get("allLocations")
    names = [name for item in extra if (name := _text(item))] if isinstance(extra, list) else []
    if location is None and names:
        location, names = names[0], names[1:]
    others = tuple(dict.fromkeys(name for name in names if name != location))
    return location, others


# ------------------------------------------------------------------ description


def _plain(raw: dict[str, Any], plain_key: str, html_key: str) -> str:
    plain = _text(raw.get(plain_key))
    if plain:
        return plain
    markup = raw.get(html_key)
    return html_to_text(markup) if isinstance(markup, str) else ""


def _description(raw: dict[str, Any]) -> str | None:
    """The posting's text: its description, each titled list (responsibilities, requirements...) and the closing text."""
    parts = [_plain(raw, "descriptionPlain", "description")]
    lists = raw.get("lists")
    if isinstance(lists, list):
        for item in lists:
            if not isinstance(item, dict):
                continue
            heading = _text(item.get("text"))
            content = item.get("content")
            body = html_to_text(content) if isinstance(content, str) else ""
            if body:
                parts.append(f"{heading}\n{body}" if heading else body)
    parts.append(_plain(raw, "additionalPlain", "additional"))
    text = "\n\n".join(part for part in parts if part)
    return text or None


# ------------------------------------------------------------------ salary

_MIN_ANNUAL, _MAX_ANNUAL = 10_000, 5_000_000


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) == float("inf"):
        return None
    return float(value)


def _salary_from_range(raw: object) -> SalaryRange | None:
    """Lever's explicit ``salaryRange`` when it is an annual one: hourly, monthly or implausible figures are ignored."""
    if not isinstance(raw, dict):
        return None
    interval = (_text(raw.get("interval")) or "").lower()
    if interval and "year" not in interval and "annual" not in interval:
        return None  # per-hour / per-month / per-week: never converted into a guessed annual figure
    low, high = _number(raw.get("min")), _number(raw.get("max"))
    known = [value for value in (low, high) if value is not None]
    if not known or any(not _MIN_ANNUAL <= value <= _MAX_ANNUAL for value in known):
        return None
    if low is not None and high is not None and low > high:
        return None
    currency = _text(raw.get("currency"))
    return SalaryRange(minimum=low, maximum=high, currency=currency.upper() if currency else None)


# ------------------------------------------------------------------ mapping


def parse_listing(site: str, raw: object) -> JobListing | None:
    """One posting as the cheap pre-filter sees it, or None if it has no usable id and title."""
    if not isinstance(raw, dict):
        return None
    external_id, title = _posting_id(raw.get("id")), _text(raw.get("text"))
    if external_id is None or title is None:
        return None
    location, _ = _locations(raw)
    return JobListing(
        source=SOURCE,
        board_token=site,
        external_id=external_id,
        title=title,
        company=None,  # Lever does not say; the site name stands in
        url=_http_url(raw.get("hostedUrl")) or _http_url(raw.get("applyUrl")),
        location=location,
        posted_at=_created_at(raw.get("createdAt")),
    )


def parse_job(site: str, raw: object) -> DiscoveredJob:
    """A full posting -> ``DiscoveredJob``. Raises LeverError if it is unusable."""
    listing = parse_listing(site, raw)
    if listing is None or not isinstance(raw, dict):
        raise LeverError("Posting is missing its id or title.")
    categories = raw.get("categories") if isinstance(raw.get("categories"), dict) else {}
    description = _description(raw)

    salary, salary_source = _salary_from_range(raw.get("salaryRange")), None
    if salary is not None:
        salary_source = "salaryRange"
    elif raw.get("salaryRange") is None and description:
        salary = parse_salary_text(_text(raw.get("salaryDescriptionPlain")) or description)
        salary_source = "description" if salary else None

    location, offices = _locations(raw)
    verdict = classify_location(location_text(location, offices))
    return DiscoveredJob(
        source=SOURCE,
        external_id=listing.external_id,
        board_token=site,
        title=listing.title,
        company=None,
        url=listing.url,
        location=location,
        offices=offices,
        description=description,
        salary=salary,
        salary_source=salary_source,
        salary_text=format_salary(salary) if salary else None,
        posted_at=listing.posted_at,
        updated_at=None,
        location_verdict=verdict,
        review_flags=(ReviewFlag.LOCATION_UNCONFIRMED,) if verdict is LocationVerdict.AMBIGUOUS else (),
        workplace_type=_workplace_type(raw.get("workplaceType")),
        employment_type=_text(categories.get("commitment")),
    )


# ------------------------------------------------------------------ client


class LeverClient:
    """Fetches a Lever site's postings. Pass ``client`` to inject a transport in tests."""

    #: How the discovery service names this source (saved as the job's ``source``) and its sites.
    source = SOURCE
    label = "Lever"
    unit = "site"
    token_name = "site name"

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        user_agent: str = USER_AGENT,
        base_url: str = BASE_URL,
        page_size: int = PAGE_SIZE,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.Client(follow_redirects=False)
        self._timeout = httpx.Timeout(timeout, connect=min(10.0, timeout))
        self._timeout_seconds = timeout
        self._headers = {"User-Agent": user_agent, "Accept": "application/json"}
        self._base_url = base_url.rstrip("/")
        self._page_size = page_size
        #: What the last ``list_jobs`` read, so ``get_job`` needs no request.
        self._postings: dict[tuple[str, str], Any] = {}

    def __enter__(self) -> LeverClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def list_jobs(self, board_token: str) -> BoardListing:
        """Every published posting of a site, page by page. Malformed entries are skipped, not fatal."""
        site = self._check_site(board_token)
        entries: list[Any] = []
        seen: set[str] = set()
        for page in range(MAX_PAGES):
            payload = self._get_json(
                f"{self._base_url}/{site}",
                {"mode": "json", "limit": str(self._page_size), "skip": str(page * self._page_size)},
            )
            if not isinstance(payload, list):
                raise LeverError(f"Site '{site}' returned an unexpected response.")
            fresh = [entry for entry in payload if self._is_new(entry, seen)]
            entries.extend(fresh)
            if len(payload) < self._page_size or not fresh:
                break  # a short page is the last one; a page with nothing new means the API ignored `skip`
        else:
            logger.warning("Lever site '%s': stopped after %d pages", site, MAX_PAGES)

        jobs: list[JobListing] = []
        self._postings = {key: value for key, value in self._postings.items() if key[0] != site}
        for entry in entries:
            listing = parse_listing(site, entry)
            if listing is not None:
                jobs.append(listing)
                self._postings[(site, listing.external_id)] = entry
        skipped = len(entries) - len(jobs)
        if skipped:
            logger.warning("Lever site '%s': skipped %d malformed postings", site, skipped)
        return BoardListing(board_token=site, jobs=tuple(jobs), skipped=skipped)

    def get_job(self, board_token: str, job_id: int | str) -> DiscoveredJob:
        """One posting with its description, from what ``list_jobs`` read (no request)."""
        site = self._check_site(board_token)
        raw = self._postings.get((site, str(job_id)))
        if raw is None:
            raise LeverError(f"Posting {job_id!r} was not in the list read for site '{site}'.")
        return parse_job(site, raw)

    @staticmethod
    def _is_new(entry: object, seen: set[str]) -> bool:
        """Malformed entries always pass through (they are counted later); a repeated id is dropped."""
        identifier = _posting_id(entry.get("id")) if isinstance(entry, dict) else None
        if identifier is None:
            return True
        if identifier in seen:
            return False
        seen.add(identifier)
        return True

    @staticmethod
    def _check_site(board_token: str) -> str:
        site = board_token.strip() if isinstance(board_token, str) else ""
        if not SITE_PATTERN.match(site):
            raise LeverError(f"Invalid Lever site name: {board_token!r}")
        return site

    def _get_json(self, url: str, params: dict[str, str]) -> Any:
        try:
            response = self._client.get(url, params=params, headers=self._headers, timeout=self._timeout)
        except httpx.TimeoutException as exc:
            raise LeverError(f"Request timed out after {self._timeout_seconds:g}s: {url}") from exc
        except httpx.HTTPError as exc:
            raise LeverError(f"Network error ({type(exc).__name__}) for {url}") from exc

        if response.status_code == 404:
            raise LeverNotFoundError(f"Not found (HTTP 404): {url}")
        if response.status_code == 429:
            wait = response.headers.get("Retry-After", "").strip()
            hint = f" Retry after {wait}s." if wait.isdigit() else ""
            raise LeverError(f"Lever is rate limiting requests (HTTP 429); try later.{hint}")
        if not response.is_success:
            raise LeverError(f"Unexpected HTTP {response.status_code} for {url}")
        try:
            return response.json()
        except ValueError as exc:
            raise LeverError(f"Invalid JSON in response from {url}") from exc
