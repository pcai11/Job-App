"""Client for Greenhouse's public Job Board API (read-only, no authentication).

Endpoints used (GET only):

- ``/v1/boards/{token}/jobs``: every job on a company's board, without descriptions.
- ``/v1/boards/{token}/jobs/{id}?content=true&pay_transparency=true``: one job with
  its description and, where the company publishes it, structured pay ranges.
  ``pay_transparency=true`` is an official parameter; without it the API omits
  ``pay_input_ranges`` entirely.

The client never touches SQLite, the web API, or any file. All failures surface as
``GreenhouseError`` (or its ``NotFoundError`` subclass) so a caller can skip one
bad board or job and carry on. There are deliberately no automatic retries.
"""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

import httpx

from src.discovery.filters import (
    LocationVerdict,
    ReviewFlag,
    SalaryRange,
    classify_location,
    parse_salary_text,
)
from src.discovery.models import (
    BoardListing,
    DiscoveredJob,
    JobListing,
    SourceError,
    SourceNotFoundError,
    format_salary,
    location_text,
)

SOURCE = "greenhouse"
BASE_URL = "https://boards-api.greenhouse.io/v1/boards"
USER_AGENT = "local-job-agent/0.1 (personal, non-commercial job search tool)"
DEFAULT_TIMEOUT = 20.0

logger = logging.getLogger(__name__)

_BOARD_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class GreenhouseError(SourceError):
    """A request failed or returned something unusable."""


class NotFoundError(GreenhouseError, SourceNotFoundError):
    """HTTP 404. Greenhouse answers the same way for an unknown board and an unknown job."""


# ------------------------------------------------------------------ value helpers


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _job_id(value: object) -> str | None:
    """A Greenhouse job id as a normalized digit string, or None if it isn't one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return str(value)
    if isinstance(value, str) and value.strip().isdigit() and int(value) > 0:
        return str(int(value))
    return None


def _timestamp(value: object) -> str | None:
    """ISO-8601 with an offset -> UTC ISO-8601; anything else (including naive) -> None."""
    text = _text(value)
    if text is None:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None  # unknown timezone: leave unknown rather than guess
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def _http_url(value: object) -> str | None:
    text = _text(value)
    if text is None:
        return None
    return text if re.match(r"^https?://[^\s/]+", text, re.I) else None


def _location_name(value: object) -> str | None:
    return _text(value.get("name")) if isinstance(value, dict) else None


def _office_names(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    names = (_text(item.get("name")) for item in value if isinstance(item, dict))
    return tuple(name for name in names if name)


# ------------------------------------------------------------------ description


_BLOCK_TAGS = {"div", "br", "li", "ul", "ol", "tr", "table", "section", "article", "blockquote", "hr"}
_PARAGRAPH_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6"}
_SKIPPED_TAGS = {"script", "style"}


class _TextExtractor(HTMLParser):
    """Collects text, ensuring block elements start on their own line without doubling breaks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0
        self._trailing_newlines = 0

    def _break(self, newlines: int) -> None:
        """Make the text end with at least ``newlines`` line breaks (never at the very start)."""
        missing = newlines - self._trailing_newlines
        if self.parts and missing > 0:
            self.parts.append("\n" * missing)
            self._trailing_newlines = newlines

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self._skip_depth += 1
        elif self._skip_depth:
            return
        elif tag == "br":
            self.parts.append("\n")
            self._trailing_newlines += 1
        elif tag in _PARAGRAPH_TAGS:
            self._break(2)
        elif tag in _BLOCK_TAGS:
            self._break(1)
        if tag == "li" and not self._skip_depth:
            self.parts.append("- ")
            self._trailing_newlines = 0

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif self._skip_depth:
            return
        elif tag in _PARAGRAPH_TAGS:
            self._break(2)
        elif tag in _BLOCK_TAGS:
            self._break(1)

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        text = re.sub(r"\s+", " ", data)  # source newlines/indentation are just whitespace
        if text == " ":
            if self.parts and self._trailing_newlines == 0:
                self.parts.append(" ")  # a space between inline elements
            return
        self.parts.append(text)
        self._trailing_newlines = 0


def html_to_text(content: str) -> str:
    """Greenhouse's HTML-escaped ``content`` -> readable plain text.

    Paragraphs and headings become blank-line separated blocks, list items become
    "- " lines, scripts/styles are dropped, and entities (``&mdash;``, ``&amp;``,
    ``&nbsp;``) are decoded. Greenhouse escapes the whole HTML document once
    (``&lt;p&gt;``), which is undone first.
    """
    if "&lt;" in content and "<" not in content:
        content = html.unescape(content)
    extractor = _TextExtractor()
    extractor.feed(content)
    extractor.close()
    text = "".join(extractor.parts).replace("\xa0", " ")
    lines = (re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ------------------------------------------------------------------ salary

_NOT_ANNUAL_TITLE = re.compile(r"hour|hr\b|month|week|day|daily", re.I)
_MIN_ANNUAL, _MAX_ANNUAL = 10_000, 5_000_000


def _dollars(cents: object) -> float | None:
    if isinstance(cents, bool) or not isinstance(cents, (int, float)):
        return None
    value = cents / 100
    return value if value == value and abs(value) != float("inf") else None


def _salary_from_pay_ranges(raw: object) -> SalaryRange | None:
    """Combine ``pay_input_ranges`` into one range (lowest minimum, highest maximum).

    Entries that look hourly/monthly, are implausible as annual pay, or are reversed
    are ignored. USD wins over other currencies when both appear.
    """
    if not isinstance(raw, list):
        return None
    by_currency: dict[str | None, list[tuple[float | None, float | None]]] = {}
    for item in raw:
        if not isinstance(item, dict) or _NOT_ANNUAL_TITLE.search(str(item.get("title") or "")):
            continue
        low, high = _dollars(item.get("min_cents")), _dollars(item.get("max_cents"))
        known = [value for value in (low, high) if value is not None]
        if not known or any(not _MIN_ANNUAL <= value <= _MAX_ANNUAL for value in known):
            continue
        if low is not None and high is not None and low > high:
            continue
        currency = _text(item.get("currency_type"))
        by_currency.setdefault(currency.upper() if currency else None, []).append((low, high))
    if not by_currency:
        return None
    currency = "USD" if "USD" in by_currency else next(iter(by_currency))
    lows = [low for low, _ in by_currency[currency] if low is not None]
    highs = [high for _, high in by_currency[currency] if high is not None]
    return SalaryRange(
        minimum=min(lows) if lows else None,
        maximum=max(highs) if highs else None,
        currency=currency,
    )


# ------------------------------------------------------------------ mapping


def parse_listing(board_token: str, raw: object) -> JobListing | None:
    """One entry of a board listing, or None if it has no usable id and title."""
    if not isinstance(raw, dict):
        return None
    external_id, title = _job_id(raw.get("id")), _text(raw.get("title"))
    if external_id is None or title is None:
        return None
    return JobListing(
        source=SOURCE,
        board_token=board_token,
        external_id=external_id,
        title=title,
        company=_text(raw.get("company_name")),
        url=_http_url(raw.get("absolute_url")),
        location=_location_name(raw.get("location")),
        posted_at=_timestamp(raw.get("first_published")),
        updated_at=_timestamp(raw.get("updated_at")),
    )


def parse_job(board_token: str, raw: object) -> DiscoveredJob:
    """A full job-detail response -> ``DiscoveredJob``. Raises GreenhouseError if unusable."""
    if not isinstance(raw, dict):
        raise GreenhouseError("Job detail was not a JSON object.")
    external_id, title = _job_id(raw.get("id")), _text(raw.get("title"))
    if external_id is None or title is None:
        raise GreenhouseError("Job detail is missing its id or title.")

    content = raw.get("content")
    description = html_to_text(content) if isinstance(content, str) else ""
    description = description or None

    salary, salary_source = _salary_from_pay_ranges(raw.get("pay_input_ranges")), None
    if salary is not None:
        salary_source = "pay_input_ranges"
    elif description:
        salary = parse_salary_text(description)
        salary_source = "description" if salary else None

    location, offices = _location_name(raw.get("location")), _office_names(raw.get("offices"))
    verdict = classify_location(location_text(location, offices))
    return DiscoveredJob(
        source=SOURCE,
        external_id=external_id,
        board_token=board_token,
        title=title,
        company=_text(raw.get("company_name")),
        url=_http_url(raw.get("absolute_url")),
        location=location,
        offices=offices,
        description=description,
        salary=salary,
        salary_source=salary_source,
        salary_text=format_salary(salary) if salary else None,
        posted_at=_timestamp(raw.get("first_published")),
        updated_at=_timestamp(raw.get("updated_at")),
        location_verdict=verdict,
        review_flags=(ReviewFlag.LOCATION_UNCONFIRMED,)
        if verdict is LocationVerdict.AMBIGUOUS
        else (),
    )


# ------------------------------------------------------------------ client


class GreenhouseClient:
    """Fetches job boards and jobs. Pass ``client`` to inject a transport in tests."""

    #: How the discovery service names this source (saved as the job's ``source``) and its boards.
    source = SOURCE
    label = "Greenhouse"
    unit = "board"
    token_name = "board token"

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

    def __enter__(self) -> GreenhouseClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def list_jobs(self, board_token: str) -> BoardListing:
        """Every job on a board (no descriptions). Malformed entries are skipped, not fatal."""
        token = self._check_token(board_token)
        payload = self._get_json(f"{self._base_url}/{token}/jobs")
        entries = payload.get("jobs") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            raise GreenhouseError(f"Board '{token}' returned an unexpected response.")
        jobs = [listing for entry in entries if (listing := parse_listing(token, entry))]
        skipped = len(entries) - len(jobs)
        if skipped:
            logger.warning("Greenhouse board '%s': skipped %d malformed job entries", token, skipped)
        return BoardListing(board_token=token, jobs=tuple(jobs), skipped=skipped)

    def get_job(self, board_token: str, job_id: int | str) -> DiscoveredJob:
        """One job with its description and pay ranges."""
        token = self._check_token(board_token)
        wanted = _job_id(job_id)
        if wanted is None:
            raise GreenhouseError(f"Invalid Greenhouse job id: {job_id!r}")
        payload = self._get_json(
            f"{self._base_url}/{token}/jobs/{wanted}",
            params={"content": "true", "pay_transparency": "true"},
        )
        job = parse_job(token, payload)
        if job.external_id != wanted:
            raise GreenhouseError(f"Asked for job {wanted} but received job {job.external_id}.")
        return job

    @staticmethod
    def _check_token(board_token: str) -> str:
        token = board_token.strip() if isinstance(board_token, str) else ""
        if not _BOARD_TOKEN.match(token):
            raise GreenhouseError(f"Invalid Greenhouse board token: {board_token!r}")
        return token

    def _get_json(self, url: str, params: dict[str, str] | None = None) -> Any:
        try:
            response = self._client.get(
                url, params=params, headers=self._headers, timeout=self._timeout
            )
        except httpx.TimeoutException as exc:
            raise GreenhouseError(
                f"Request timed out after {self._timeout_seconds:g}s: {url}"
            ) from exc
        except httpx.HTTPError as exc:
            raise GreenhouseError(f"Network error ({type(exc).__name__}) for {url}") from exc

        if response.status_code == 404:
            raise NotFoundError(f"Not found (HTTP 404): {url}")
        if response.status_code == 429:
            raise GreenhouseError("Greenhouse is rate limiting requests (HTTP 429); try later.")
        if not response.is_success:
            raise GreenhouseError(f"Unexpected HTTP {response.status_code} for {url}")
        try:
            return response.json()
        except ValueError as exc:
            raise GreenhouseError(f"Invalid JSON in response from {url}") from exc
