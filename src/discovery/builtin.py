"""Built In Boston assisted import: validating a posting address the user pasted.

Built In publishes no job-postings API and restricts automated access, so nothing here ever fetches, follows or parses a
Built In page. The user finds a posting in their own browser and pastes its address; this module only checks that the
address is a Built In posting address and returns it cleaned up.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

SOURCE = "builtin"
BOSTON_JOBS_URL = "https://builtin.com/jobs/boston"
HOSTS = frozenset({"builtin.com", "www.builtin.com"})
MAX_URL = 2000


class BuiltInURLError(ValueError):
    """The pasted address is not a Built In job posting address."""


def validate_builtin_url(value: str) -> str:
    """The posting address (without ``#fragment``), or ``BuiltInURLError``. Never makes a request.

    Must be ``https://builtin.com/job/...`` (or ``www.builtin.com``): no other scheme, host, port, embedded credentials,
    or page type (for example the ``/jobs/boston`` listing) is accepted.
    """
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise BuiltInURLError("Paste the Built In job posting address.")
    if len(text) > MAX_URL or re.search(r"[\s\x00-\x1f\x7f]", text):
        raise BuiltInURLError("That is not a valid web address.")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise BuiltInURLError("That is not a valid web address.") from None
    if parts.scheme.lower() != "https":
        raise BuiltInURLError("The address must start with https://.")
    if parts.username is not None or parts.password is not None or port not in (None, 443):
        raise BuiltInURLError("That is not a valid Built In address.")
    if (parts.hostname or "").lower().rstrip(".") not in HOSTS:
        raise BuiltInURLError("Only builtin.com job posting addresses can be imported here.")
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) < 2 or segments[0].lower() != "job":
        raise BuiltInURLError(
            "That is not a job posting address. Open the job on Built In and copy its address (builtin.com/job/...)."
        )
    return urlunsplit(("https", parts.netloc.lower().rstrip("."), parts.path, parts.query, ""))
