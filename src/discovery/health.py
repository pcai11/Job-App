"""Discovery run health: sanitizing messages, what each provider can tell us, and the per-source health view.

Pure helpers with no I/O. The only things ever stored or returned about a run are counts, statuses, times and short
sanitized messages: never job descriptions, credentials, configuration contents, local file paths or stack traces.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from src.models import DiscoveryConfig, SourceHealthRecord

#: Every discovery source, in display order.
SOURCES = ("greenhouse", "lever", "ashby")

RunStatus = str  # "success" | "partial_success" | "failed" | "skipped"

MAX_MESSAGE = 300

# Local file locations (Windows drive paths, UNC paths, and common unix home / temp / app directories).
_PATHS = re.compile(
    r"(?:(?<![A-Za-z])[A-Za-z]:[\\/](?![\\/])[^\s'\"<>|]*)|(?:\\\\[^\s'\"<>|]+)|(?:/(?:home|Users|root|tmp|var|etc|opt|srv|mnt)/[^\s'\"<>|]*)"
)
# Things that look like secrets: bearer tokens, API keys, and key=value / key: value pairs for credential-ish names.
_SECRETS = re.compile(
    r"(?i)(?:bearer\s+[A-Za-z0-9._~+/=-]+)|(?:\bsk-[A-Za-z0-9_-]{8,})"
    r"|(?:\b(?:api[_-]?key|apikey|token|secret|password|passwd|authorization|auth)\b\s*[=:]\s*(?:bearer\s+)?\S+)"
)
_TRACE = re.compile(r"Traceback \(most recent call last\)")


def sanitize_message(message: object, *, limit: int = MAX_MESSAGE) -> str:
    """A short, single-line message safe to store and return: no local paths, secrets or stack traces.

    Only the first line is kept (a traceback is cut off entirely), paths become ``<path>``, secret-looking values
    become ``<redacted>``, and the result is capped at ``limit`` characters. Public web addresses are left alone.
    """
    text = str(message)
    text = _TRACE.split(text)[0]
    text = next((line.strip() for line in text.splitlines() if line.strip()), "")
    text = _SECRETS.sub("<redacted>", text)
    text = _PATHS.sub("<path>", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def unexpected_error_summary(source: str, exc: BaseException) -> str:
    """What is reported when a source fails in a way nobody planned for: the exception's type, never a trace."""
    detail = sanitize_message(exc, limit=160)
    suffix = f": {detail}" if detail else ""
    return f"{source.capitalize()} failed unexpectedly ({type(exc).__name__}){suffix}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def status_for(attempted: int, succeeded: int, partial: bool) -> RunStatus:
    """The status of a source or board: nothing attempted is ``skipped``; nothing succeeded is ``failed``; some trouble
    (a board that failed, or a job that could not be read) is ``partial_success``. A site that answered with zero postings
    is a plain ``success``: it is the failures, not the emptiness, that make a run bad."""
    if attempted == 0:
        return "skipped"
    if succeeded == 0:
        return "failed"
    return "partial_success" if partial or succeeded < attempted else "success"


def overall_status(statuses: list[RunStatus]) -> RunStatus:
    """One status for a whole run from its sources' (skipped sources do not count against it)."""
    ran = [status for status in statuses if status != "skipped"]
    if not ran:
        return "skipped"
    if all(status == "failed" for status in ran):
        return "failed"
    return "success" if all(status == "success" for status in ran) else "partial_success"


# ------------------------------------------------------------------ what each provider exposes


@dataclass(frozen=True)
class SourceCapabilities:
    """What a provider's public API tells us about a posting's age and closure (checked against its documentation)."""

    published: str
    updated: str
    closed: str


CAPABILITIES: dict[str, SourceCapabilities] = {
    "greenhouse": SourceCapabilities(
        published="first_published (UTC)",
        updated="updated_at",
        closed="not exposed: a closed job simply leaves the board listing",
    ),
    "lever": SourceCapabilities(
        published="createdAt (when the posting was created)",
        updated="not exposed",
        closed="not exposed: a closed posting simply leaves the list",
    ),
    "ashby": SourceCapabilities(
        published="publishedAt (the last publish)",
        updated="not exposed",
        closed="not exposed: isListed=false means unlisted, not closed",
    ),
}


# ------------------------------------------------------------------ the health view


@dataclass
class BoardHealth:
    board: str
    last_attempt_at: str | None = None
    last_success_at: str | None = None
    last_status: RunStatus | None = None
    last_retrieved: int | None = None
    last_error: str | None = None


@dataclass
class SourceHealth:
    source: str
    configured: bool
    #: What this provider can and cannot say about a posting's age and closure.
    published: str = ""
    updated: str = ""
    closed: str = ""
    last_attempt_at: str | None = None
    last_success_at: str | None = None
    last_status: RunStatus | None = None
    last_retrieved: int | None = None
    last_error: str | None = None
    boards: list[BoardHealth] = field(default_factory=list)


def build_health(config: DiscoveryConfig | None, records: list[SourceHealthRecord]) -> list[SourceHealth]:
    """Each source's configuration and last real run, from the config and the stored records (nothing is fetched).

    Only boards that are still configured are listed. A source or board that was never run has no times or status.
    """
    configured = {
        "greenhouse": list(config.greenhouse.boards) if config else [],
        "lever": list(config.lever.sites) if config else [],
        "ashby": list(config.ashby.boards) if config else [],
    }
    by_key = {(record.source, record.board): record for record in records}
    result: list[SourceHealth] = []
    for source in SOURCES:
        caps = CAPABILITIES[source]
        health = SourceHealth(source=source, configured=bool(configured[source]), published=caps.published, updated=caps.updated, closed=caps.closed)
        whole = by_key.get((source, ""))
        if whole is not None:
            health.last_attempt_at = whole.last_attempt_at
            health.last_success_at = whole.last_success_at
            health.last_status = whole.last_status
            health.last_retrieved = whole.last_retrieved
            health.last_error = whole.last_error
        for board in configured[source]:
            record = by_key.get((source, board))
            health.boards.append(
                BoardHealth(board=board)
                if record is None
                else BoardHealth(
                    board=board,
                    last_attempt_at=record.last_attempt_at,
                    last_success_at=record.last_success_at,
                    last_status=record.last_status,
                    last_retrieved=record.last_retrieved,
                    last_error=record.last_error,
                )
            )
        result.append(health)
    return result
