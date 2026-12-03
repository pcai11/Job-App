"""A fake Lever Postings API served over httpx.MockTransport, with synthetic data. No network."""

from __future__ import annotations

import re

import httpx

from src.discovery.lever import LeverClient

LONG_DESCRIPTION = (
    "Build backend services in Python.\n\nThe salary range for this role is $120,000 - $150,000 USD per year."
)


def posting(n: int = 1, text: str = "Software Engineer", location: str | None = "San Francisco, CA", **extra: object) -> dict:
    """One posting as the Postings API returns it (``mode=json``)."""
    categories: dict = {"commitment": "Full-time", "team": "Platform", "department": "Engineering"}
    if location is not None:
        categories["location"] = location
        categories["allLocations"] = [location]
    data: dict = {
        "id": f"11111111-2222-3333-4444-{n:012d}",
        "text": text,
        "categories": categories,
        "country": "US",
        "workplaceType": "hybrid",
        "descriptionPlain": LONG_DESCRIPTION,
        "description": "<div>ignored when a plain description is present</div>",
        "lists": [{"text": "Requirements", "content": "<li>Python</li><li>SQL</li>"}],
        "additionalPlain": "We are an equal opportunity employer.",
        "hostedUrl": f"https://jobs.lever.co/acme/11111111-2222-3333-4444-{n:012d}",
        "applyUrl": f"https://jobs.lever.co/acme/11111111-2222-3333-4444-{n:012d}/apply",
        "createdAt": 1_760_000_000_000,
    }
    data.update(extra)
    return data


class FakeLever:
    """Sites and their postings, with paging (``limit`` / ``skip``) and per-site failure modes."""

    def __init__(self) -> None:
        self.sites: dict[str, list] = {}
        self.fail: dict[str, httpx.Response | Exception] = {}
        self.requests: list[httpx.Request] = []
        #: When true the API ignores ``limit`` / ``skip`` and always returns everything.
        self.ignore_paging = False

    def add_site(self, site: str, postings: list) -> None:
        self.sites[site] = postings

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]

    @property
    def skips(self) -> list[int]:
        return [int(request.url.params.get("skip", "0")) for request in self.requests]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        match = re.fullmatch(r"/v0/postings/([^/]+)", request.url.path)
        assert match, f"unexpected Lever path {request.url.path}"
        site = match.group(1)
        assert request.method == "GET"  # the integration only ever reads
        if site in self.fail:
            outcome = self.fail[site]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        if site not in self.sites:
            return httpx.Response(404, json={"ok": False, "error": "Document not found"})
        postings = self.sites[site]
        if not self.ignore_paging:
            limit = int(request.url.params.get("limit", len(postings) or 1))
            skip = int(request.url.params.get("skip", "0"))
            postings = postings[skip : skip + limit]
        return httpx.Response(200, json=postings)

    def client(self, **kwargs: object) -> LeverClient:
        return LeverClient(httpx.Client(transport=httpx.MockTransport(self.handle)), **kwargs)  # type: ignore[arg-type]
