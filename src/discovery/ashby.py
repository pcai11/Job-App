"""Client for Ashby's public job-posting API (read-only, no authentication).

https://developers.ashbyhq.com/docs/public-job-posting-api

Endpoint used (GET only): ``https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true``, one
JSON document with a ``jobs`` list. The documented API has no pagination, and every posting already carries its
description, so there is one request per board and ``get_job`` is answered from what ``list_jobs`` just read.

Where the documentation is silent, nothing is guessed:

* There is no documented per-job ``id``. The posting's identity is an ``id`` field if the response happens to carry
  one, otherwise ``<board>/<last path segment of its own jobUrl>`` (a slug is only unique within its board); a posting
  with neither is skipped as malformed.
* ``isListed: false`` marks a posting that is reachable only by direct link, so it is not treated as published.
* Compensation is read only from a job's own ``compensation`` (the documentation shows it both there and at the top
  level of the response), and only an explicit annual ``Salary`` component with a currency counts.
* The company is not named by the API (the board name is used), and ``isRemote`` is never used to decide eligibility.

The client never touches SQLite, the web API, or any file. All failures surface as ``AshbyError`` (or its
``AshbyNotFoundError`` subclass) so a caller can skip one bad board and carry on. There are no automatic retries.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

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

SOURCE = "ashby"
BASE_URL = "https://api.ashbyhq.com/posting-api/job-board"
USER_AGENT = "local-job-agent/0.1 (personal, non-commercial job search tool)"
DEFAULT_TIMEOUT = 20.0

logger = logging.getLogger(__name__)

#: An Ashby job board name: the slug in ``jobs.ashbyhq.com/<board>``.
BOARD_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_POSTING_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")


class AshbyError(SourceError):
    """A request failed or returned something unusable."""


class AshbyNotFoundError(AshbyError, SourceNotFoundError):
    """HTTP 404: there is no Ashby job board with that name."""


# ------------------------------------------------------------------ value helpers


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _http_url(value: object) -> str | None:
    text = _text(value)
    return text if text and re.match(r"^https?://[^\s/]+", text, re.I) else None


def _posting_id(board: str, raw: dict[str, Any]) -> str | None:
    """The posting's stable id: an ``id`` field if there is one, else ``<board>/<last segment of its own jobUrl>``.

    A job-URL slug is only unique within its board, so a derived id carries the board name: two companies can never
    end up with the same id.
    """
    explicit = _text(raw.get("id"))
    if explicit and _POSTING_ID.match(explicit):
        return explicit
    url = _http_url(raw.get("jobUrl"))
    if url is None:
        return None
    segment = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    return f"{board}/{segment}" if segment and _POSTING_ID.match(segment) else None


def _published_at(value: object) -> str | None:
    """ISO-8601 with an offset -> UTC ISO-8601; anything else (including a naive time) stays unknown."""
    text = _text(value)
    if text is None:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


_WORKPLACE = {"onsite": "onsite", "remote": "remote", "hybrid": "hybrid"}
_EMPLOYMENT = {
    "fulltime": "Full-time", "parttime": "Part-time", "intern": "Intern", "contract": "Contract", "temporary": "Temporary",
}  # fmt: skip


def _enum(value: object, table: dict[str, str]) -> str | None:
    text = (_text(value) or "").lower().replace("-", "").replace("_", "").replace(" ", "")
    return table.get(text)


def _address_text(address: object) -> str | None:
    postal = address.get("postalAddress") if isinstance(address, dict) else None
    if not isinstance(postal, dict):
        return None
    parts = [part for key in ("addressLocality", "addressRegion", "addressCountry") if (part := _text(postal.get(key)))]
    return ", ".join(parts) or None


def _locations(raw: dict[str, Any]) -> tuple[str | None, tuple[str, ...]]:
    """The posting's location and its secondary locations, as Ashby lists them (a structured address only as a fallback)."""
    location = _text(raw.get("location")) or _address_text(raw.get("address"))
    extra = raw.get("secondaryLocations")
    names: list[str] = []
    if isinstance(extra, list):
        for item in extra:
            name = _text(item.get("location")) if isinstance(item, dict) else _text(item)
            if name:
                names.append(name)
    return location, tuple(dict.fromkeys(name for name in names if name != location))


def _description(raw: dict[str, Any]) -> str | None:
    plain = _text(raw.get("descriptionPlain"))
    if plain:
        return plain
    markup = raw.get("descriptionHtml")
    return (html_to_text(markup) if isinstance(markup, str) else "") or None


# ------------------------------------------------------------------ salary

_MIN_ANNUAL, _MAX_ANNUAL = 10_000, 5_000_000


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) == float("inf"):
        return None
    return float(value)


def _components(compensation: dict[str, Any]) -> list[Any]:
    summary = compensation.get("summaryComponents")
    if isinstance(summary, list) and summary:
        return summary
    found: list[Any] = []
    tiers = compensation.get("compensationTiers")
    for tier in tiers if isinstance(tiers, list) else []:
        components = tier.get("components") if isinstance(tier, dict) else None
        found.extend(components if isinstance(components, list) else [])
    return found


def _salary_from_compensation(compensation: dict[str, Any]) -> SalaryRange | None:
    """An explicit annual ``Salary`` component with a currency. Equity, bonus, hourly and unstated intervals never count.

    Several salary components (for example one per location tier) combine into the lowest minimum and highest maximum;
    USD wins over other currencies.
    """
    by_currency: dict[str, list[tuple[float | None, float | None]]] = {}
    for component in _components(compensation):
        if not isinstance(component, dict) or (_text(component.get("compensationType")) or "").lower() != "salary":
            continue
        if "year" not in (_text(component.get("interval")) or "").lower():
            continue
        currency = _text(component.get("currencyCode"))
        low, high = _number(component.get("minValue")), _number(component.get("maxValue"))
        known = [value for value in (low, high) if value is not None]
        if not currency or not known or any(not _MIN_ANNUAL <= value <= _MAX_ANNUAL for value in known):
            continue
        if low is not None and high is not None and low > high:
            continue
        by_currency.setdefault(currency.upper(), []).append((low, high))
    if not by_currency:
        return None
    currency = "USD" if "USD" in by_currency else next(iter(by_currency))
    lows = [low for low, _ in by_currency[currency] if low is not None]
    highs = [high for _, high in by_currency[currency] if high is not None]
    return SalaryRange(minimum=min(lows) if lows else None, maximum=max(highs) if highs else None, currency=currency)


# ------------------------------------------------------------------ mapping


def parse_listing(board: str, raw: object) -> JobListing | None:
    """One posting as the cheap pre-filter sees it, or None if it has no usable id and title."""
    if not isinstance(raw, dict):
        return None
    external_id, title = _posting_id(board, raw), _text(raw.get("title"))
    if external_id is None or title is None:
        return None
    location, _ = _locations(raw)
    return JobListing(
        source=SOURCE,
        board_token=board,
        external_id=external_id,
        title=title,
        company=None,  # Ashby does not say; the board name stands in
        url=_http_url(raw.get("jobUrl")) or _http_url(raw.get("applyUrl")),
        location=location,
        posted_at=_published_at(raw.get("publishedAt")),
    )


def parse_job(board: str, raw: object) -> DiscoveredJob:
    """A full posting -> ``DiscoveredJob``. Raises AshbyError if it is unusable."""
    listing = parse_listing(board, raw)
    if listing is None or not isinstance(raw, dict):
        raise AshbyError("Posting is missing its id or title.")
    description = _description(raw)

    compensation = raw.get("compensation")
    salary, salary_source = None, None
    if isinstance(compensation, dict):
        salary = _salary_from_compensation(compensation)
        salary_source = "compensation" if salary else None
    elif compensation is None and description:
        salary = parse_salary_text(description)  # no compensation block at all: an explicit range in the text
        salary_source = "description" if salary else None

    location, offices = _locations(raw)
    verdict = classify_location(location_text(location, offices))
    return DiscoveredJob(
        source=SOURCE,
        external_id=listing.external_id,
        board_token=board,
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
        workplace_type=_enum(raw.get("workplaceType"), _WORKPLACE),
        employment_type=_enum(raw.get("employmentType"), _EMPLOYMENT),
    )


# ------------------------------------------------------------------ client


class AshbyClient:
    """Fetches an Ashby job board's postings. Pass ``client`` to inject a transport in tests."""

    #: How the discovery service names this source (saved as the job's ``source``) and its boards.
    source = SOURCE
    label = "Ashby"
    unit = "board"
    token_name = "board name"

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        user_agent: str = USER_AGENT,
        base_url: str = BASE_URL,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.Client(follow_redirects=False)
        self._timeout = httpx.Timeout(timeout, connect=min(10.0, timeout))
        self._timeout_seconds = timeout
        self._headers = {"User-Agent": user_agent, "Accept": "application/json"}
        self._base_url = base_url.rstrip("/")
        #: What the last ``list_jobs`` read, so ``get_job`` needs no request.
        self._postings: dict[tuple[str, str], Any] = {}

    def __enter__(self) -> AshbyClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def list_jobs(self, board_token: str) -> BoardListing:
        """Every listed posting of a board in one request. Malformed entries are skipped, not fatal."""
        board = self._check_board(board_token)
        payload = self._get_json(f"{self._base_url}/{board}", {"includeCompensation": "true"})
        entries = payload.get("jobs") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            raise AshbyError(f"Board '{board}' returned an unexpected response.")

        self._postings = {key: value for key, value in self._postings.items() if key[0] != board}
        jobs: list[JobListing] = []
        skipped = 0
        for entry in entries:
            if isinstance(entry, dict) and entry.get("isListed") is False:
                continue  # reachable only by direct link: not a published posting
            listing = parse_listing(board, entry)
            if listing is None:
                skipped += 1
            elif (board, listing.external_id) not in self._postings:
                jobs.append(listing)
                self._postings[(board, listing.external_id)] = entry
        if skipped:
            logger.warning("Ashby board '%s': skipped %d malformed postings", board, skipped)
        return BoardListing(board_token=board, jobs=tuple(jobs), skipped=skipped)

    def get_job(self, board_token: str, job_id: int | str) -> DiscoveredJob:
        """One posting with its description, from what ``list_jobs`` read (no request)."""
        board = self._check_board(board_token)
        raw = self._postings.get((board, str(job_id)))
        if raw is None:
            raise AshbyError(f"Posting {job_id!r} was not in the list read for board '{board}'.")
        return parse_job(board, raw)

    @staticmethod
    def _check_board(board_token: str) -> str:
        board = board_token.strip() if isinstance(board_token, str) else ""
        if not BOARD_PATTERN.match(board):
            raise AshbyError(f"Invalid Ashby board name: {board_token!r}")
        return board

    def _get_json(self, url: str, params: dict[str, str]) -> Any:
        try:
            response = self._client.get(url, params=params, headers=self._headers, timeout=self._timeout)
        except httpx.TimeoutException as exc:
            raise AshbyError(f"Request timed out after {self._timeout_seconds:g}s: {url}") from exc
        except httpx.HTTPError as exc:
            raise AshbyError(f"Network error ({type(exc).__name__}) for {url}") from exc

        if response.status_code == 404:
            raise AshbyNotFoundError(f"Not found (HTTP 404): {url}")
        if response.status_code == 429:
            wait = response.headers.get("Retry-After", "").strip()
            hint = f" Retry after {wait}s." if wait.isdigit() else ""
            raise AshbyError(f"Ashby is rate limiting requests (HTTP 429); try later.{hint}")
        if not response.is_success:
            raise AshbyError(f"Unexpected HTTP {response.status_code} for {url}")
        try:
            return response.json()
        except ValueError as exc:
            raise AshbyError(f"Invalid JSON in response from {url}") from exc
