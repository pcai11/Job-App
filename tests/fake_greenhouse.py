"""A fake Greenhouse (boards-api.greenhouse.io) served over httpx.MockTransport.

Shared by the discovery tests. Data is synthetic; nothing touches the network."""

import html
import re

import httpx

from src.discovery.greenhouse import GreenhouseClient


PAY_HTML = (
    '<p>Build things.</p><p><strong>Pay Range</strong></p>'
    '<div><span>$140,000</span><span>&mdash;</span><span>$185,000 USD</span></div>'
)


def entry(job_id: int, title: str = "Software Engineer", location: str | None = "Austin, TX",
          company: str = "Example Corp", **extra: object) -> dict:  # fmt: skip
    data: dict = {
        "id": job_id,
        "title": title,
        "company_name": company,
        "absolute_url": f"https://boards.greenhouse.io/x/jobs/{job_id}?gh_jid={job_id}",
        "location": {"name": location} if location is not None else None,
        "first_published": "2026-10-01T09:30:00-04:00",
        "updated_at": "2026-10-05T12:00:00-04:00",
    }
    data.update(extra)
    return data


def detail(job: dict, content: str = PAY_HTML, **extra: object) -> dict:
    data = dict(job)
    data.update({"content": html.escape(content), "offices": [], "departments": []})
    data.update(extra)
    return data


class FakeGreenhouse:
    """A tiny stand-in for boards-api.greenhouse.io that records requests."""

    def __init__(self) -> None:
        self.boards: dict[str, dict] = {}  # token -> {"jobs": [...], "details": {id: payload}}
        self.broken_boards: dict[str, httpx.Response] = {}
        self.detail_errors: dict[str, Exception | httpx.Response] = {}  # "token/id" -> failure
        self.requests: list[str] = []

    def add_board(self, token: str, jobs: list[dict], details: dict[int, dict] | None = None) -> None:
        self.boards[token] = {
            "jobs": jobs,
            "details": details if details is not None else {j["id"]: detail(j) for j in jobs if isinstance(j, dict)},
        }

    @property
    def detail_requests(self) -> list[str]:
        return [path for path in self.requests if re.search(r"/jobs/\d+$", path)]

    @property
    def list_requests(self) -> list[str]:
        return [path for path in self.requests if path.endswith("/jobs")]

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(path)
        match = re.fullmatch(r"/v1/boards/([^/]+)/jobs(?:/(\d+))?", path)
        assert match, f"unexpected request path {path}"
        token, job_id = match.groups()
        if token in self.broken_boards:
            return self.broken_boards[token]
        if token not in self.boards:
            return httpx.Response(404, json={"status": 404, "error": "Job not found"})
        if job_id is None:
            return httpx.Response(200, json={"jobs": self.boards[token]["jobs"], "meta": {"total": 0}})
        failure = self.detail_errors.get(f"{token}/{job_id}")
        if isinstance(failure, Exception):
            raise failure
        if failure is not None:
            return failure
        payload = self.boards[token]["details"].get(int(job_id))
        if payload is None:
            return httpx.Response(404, json={"status": 404, "error": "Job not found"})
        return httpx.Response(200, json=payload)

    def client(self) -> GreenhouseClient:
        return GreenhouseClient(httpx.Client(transport=httpx.MockTransport(self.handle)))
