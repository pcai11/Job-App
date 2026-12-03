"""A fake Ashby public job-posting API served over httpx.MockTransport, with synthetic data. No network."""

from __future__ import annotations

import re

import httpx

from src.discovery.ashby import AshbyClient

DESCRIPTION = "Build backend services in Python.\n\nThe salary range for this role is $120,000 - $150,000 USD per year."


def salary_component(low: float | None = 120000, high: float | None = 150000, currency: str | None = "USD", interval: str = "1 YEAR", kind: str = "Salary") -> dict:
    return {"compensationType": kind, "interval": interval, "currencyCode": currency, "minValue": low, "maxValue": high}


def compensation(*components: dict) -> dict:
    return {"compensationTierSummary": "summary", "summaryComponents": list(components), "compensationTiers": []}


def posting(slug: str = "backend-1", title: str = "Software Engineer", location: str | None = "Houston, TX", board: str = "acme", **extra: object) -> dict:
    """One posting as documented: no ``id``; the job's own ``jobUrl`` carries its identity."""
    data: dict = {
        "title": title,
        "department": "Engineering",
        "team": "Platform",
        "isListed": True,
        "isRemote": False,
        "workplaceType": "Hybrid",
        "employmentType": "FullTime",
        "descriptionPlain": DESCRIPTION,
        "descriptionHtml": "<p>ignored when a plain description is present</p>",
        "publishedAt": "2026-10-01T09:30:00.000+00:00",
        "jobUrl": f"https://jobs.ashbyhq.com/{board}/{slug}",
        "applyUrl": f"https://jobs.ashbyhq.com/{board}/{slug}/application",
        "secondaryLocations": [],
    }
    if location is not None:
        data["location"] = location
    data.update(extra)
    return data


class FakeAshby:
    """Boards and their postings, with per-board failure modes."""

    def __init__(self) -> None:
        self.boards: dict[str, object] = {}
        self.fail: dict[str, httpx.Response | Exception] = {}
        self.requests: list[httpx.Request] = []

    def add_board(self, board: str, postings: list) -> None:
        self.boards[board] = {"apiVersion": "1", "jobs": postings}

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        match = re.fullmatch(r"/posting-api/job-board/([^/]+)", request.url.path)
        assert match, f"unexpected Ashby path {request.url.path}"
        assert request.method == "GET"  # the integration only ever reads
        board = match.group(1)
        if board in self.fail:
            outcome = self.fail[board]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        if board not in self.boards:
            return httpx.Response(404, json={"success": False, "errors": ["Board not found"]})
        return httpx.Response(200, json=self.boards[board])

    def client(self, **kwargs: object) -> AshbyClient:
        return AshbyClient(httpx.Client(transport=httpx.MockTransport(self.handle)), **kwargs)  # type: ignore[arg-type]
