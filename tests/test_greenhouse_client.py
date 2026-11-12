"""Tests for the Greenhouse client and mapping.

All HTTP is simulated with httpx.MockTransport and synthetic fixtures that follow the
structure of real Greenhouse responses (HTML escaped once with entities inside,
pay ranges in cents, offset timestamps). No real network access happens; tests/
conftest.py also blocks it outright.
"""

import html
import json
from collections.abc import Callable

import httpx
import pytest

from src.discovery.filters import (
    DropReason,
    LocationVerdict,
    ReviewFlag,
    SalaryRange,
    evaluate,
)
from src.discovery.greenhouse import (
    SOURCE,
    USER_AGENT,
    BoardListing,
    GreenhouseClient,
    GreenhouseError,
    NotFoundError,
    html_to_text,
    parse_job,
    parse_listing,
)
from src.models import JobPreferences

TOKEN = "examplecorp"

RAW_HTML = (
    '<div class="content-intro"><p>We build <strong>great</strong> things &amp; ship them.</p></div>'
    "<h3>What you'll do</h3><ul><li>Design APIs</li><li>Fix bugs&nbsp;fast</li></ul>"
    "<h3>Requirements</h3><p>3+ years&mdash;or equivalent.<br>Python experience.</p>"
    "<style>.x{color:red}</style><script>alert(1)</script>"
    '<p><strong>Pay Range</strong></p><div class="pay-range"><span>$140,000</span>'
    '<span class="divider">&mdash;</span><span>$185,000 USD</span></div>'
)
# Greenhouse escapes the whole document once, leaving entities like &mdash; inside.
ESCAPED_HTML = html.escape(RAW_HTML)


def listing_entry(**overrides: object) -> dict:
    entry: dict = {
        "id": 1001,
        "internal_job_id": 555,
        "title": "Software Engineer II",
        "company_name": "Example Corp",
        "absolute_url": f"https://boards.greenhouse.io/{TOKEN}/jobs/1001?gh_jid=1001",
        "location": {"name": "Austin, TX"},
        "first_published": "2026-10-01T09:30:00-04:00",
        "updated_at": "2026-10-05T12:00:00-04:00",
        "requisition_id": "R-1",
        "metadata": None,
        "data_compliance": [],
        "language": "en",
        "application_deadline": None,
    }
    entry.update(overrides)
    return entry


def detail_entry(**overrides: object) -> dict:
    entry = listing_entry()
    entry.update(
        {
            "content": ESCAPED_HTML,
            "offices": [{"id": 1, "name": "Austin", "location": None, "child_ids": [], "parent_id": None}],
            "departments": [{"id": 2, "name": "Engineering"}],
        }
    )
    entry.update(overrides)
    return entry


def json_response(payload: object, status: int = 200) -> httpx.Response:
    # Serialize explicitly: httpx.Response(json=None) would send no body at all.
    return httpx.Response(status, content=json.dumps(payload), headers={"Content-Type": "application/json"})


NOT_FOUND = {"status": 404, "error": "Job not found"}  # the real 404 body


class Recorder:
    """Builds a GreenhouseClient over a mock transport and remembers each request."""

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._respond = respond

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)

    def client(self, **kwargs: object) -> GreenhouseClient:
        transport = httpx.MockTransport(self.handler)
        return GreenhouseClient(httpx.Client(transport=transport), **kwargs)  # type: ignore[arg-type]


def serving(payload: object, status: int = 200) -> Recorder:
    return Recorder(lambda request: json_response(payload, status))


def failing_with(error: Exception) -> Recorder:
    def respond(request: httpx.Request) -> httpx.Response:
        raise error

    return Recorder(respond)


# ------------------------------------------------------------------ listing


def test_list_jobs_maps_listing_fields() -> None:
    recorder = serving({"jobs": [listing_entry()], "meta": {"total": 1}})

    board = recorder.client().list_jobs(TOKEN)

    assert board.board_token == TOKEN and board.skipped == 0
    (job,) = board.jobs
    assert job.source == SOURCE == "greenhouse"
    assert job.external_id == "1001"
    assert job.board_token == TOKEN
    assert job.title == "Software Engineer II"
    assert job.company == "Example Corp"
    assert job.url == f"https://boards.greenhouse.io/{TOKEN}/jobs/1001?gh_jid=1001"
    assert job.location == "Austin, TX"
    assert job.posted_at == "2026-10-01T13:30:00+00:00"  # first_published, in UTC
    assert job.updated_at == "2026-10-05T16:00:00+00:00"


def test_list_jobs_requests_the_public_listing_endpoint() -> None:
    recorder = serving({"jobs": []})

    board = recorder.client().list_jobs(f"  {TOKEN}  ")  # surrounding spaces are trimmed

    assert board == BoardListing(board_token=TOKEN, jobs=(), skipped=0)
    (request,) = recorder.requests
    assert request.method == "GET"
    assert str(request.url) == f"https://boards-api.greenhouse.io/v1/boards/{TOKEN}/jobs"


def test_malformed_listing_entries_are_skipped_individually() -> None:
    entries = [
        listing_entry(id=1),
        "not an object",
        None,
        {"title": "No id"},
        listing_entry(id=None),
        listing_entry(id=True),  # booleans are not ids
        listing_entry(id=0),
        listing_entry(id="abc"),
        listing_entry(id=2, title=None),
        listing_entry(id=3, title="   "),
        listing_entry(id="4"),  # a numeric string is a valid id
    ]

    board = serving({"jobs": entries}).client().list_jobs(TOKEN)

    assert [job.external_id for job in board.jobs] == ["1", "4"]
    assert board.skipped == 9


def test_missing_optional_listing_fields_stay_unknown() -> None:
    entry = {"id": 7, "title": "Backend Engineer"}

    (job,) = serving({"jobs": [entry]}).client().list_jobs(TOKEN).jobs

    assert (job.company, job.url, job.location, job.posted_at, job.updated_at) == (
        None, None, None, None, None,
    )  # fmt: skip


@pytest.mark.parametrize(
    "payload", [[], {}, {"jobs": None}, {"jobs": "oops"}, {"jobs": {"a": 1}}, None, "text", 5]
)
def test_unexpected_listing_shapes_are_errors(payload: object) -> None:
    with pytest.raises(GreenhouseError, match="unexpected response"):
        serving(payload).client().list_jobs(TOKEN)


# ------------------------------------------------------------------ job detail


def test_get_job_requests_content_and_pay_ranges() -> None:
    recorder = serving(detail_entry())

    recorder.client().get_job(TOKEN, 1001)

    (request,) = recorder.requests
    assert request.method == "GET"
    assert request.url.path == f"/v1/boards/{TOKEN}/jobs/1001"
    assert dict(request.url.params) == {"content": "true", "pay_transparency": "true"}


def test_get_job_maps_all_fields() -> None:
    job = serving(detail_entry()).client().get_job(TOKEN, "1001")

    assert job.source == "greenhouse"
    assert job.external_id == "1001"
    assert job.board_token == TOKEN
    assert job.company == "Example Corp"
    assert job.title == "Software Engineer II"
    assert job.url == f"https://boards.greenhouse.io/{TOKEN}/jobs/1001?gh_jid=1001"
    assert job.location == "Austin, TX"
    assert job.offices == ("Austin",)
    assert job.posted_at == "2026-10-01T13:30:00+00:00"
    assert job.updated_at == "2026-10-05T16:00:00+00:00"
    assert job.location_verdict is LocationVerdict.US
    assert job.review_flags == ()


def test_html_description_becomes_readable_plain_text() -> None:
    job = serving(detail_entry()).client().get_job(TOKEN, 1001)

    lines = (job.description or "").splitlines()
    assert "We build great things & ship them." in lines  # &amp; decoded, tags gone
    assert "What you'll do" in lines  # &#x27; decoded
    assert "- Design APIs" in lines  # list items become "- " lines
    assert "- Fix bugs fast" in lines  # &nbsp; becomes a space
    assert "3+ years—or equivalent." in lines  # &mdash; decoded
    assert "Python experience." in lines  # <br> becomes a line break
    for leftover in ("<", ">", "&lt;", "&amp;", "&mdash;", "alert(1)", "color:red"):
        assert leftover not in (job.description or "")


def test_html_to_text_handles_structure_and_bad_input() -> None:
    assert html_to_text("<p>One</p><p>Two</p>") == "One\n\nTwo"
    assert html_to_text("<ul><li>A</li><li>B</li></ul>") == "- A\n- B"
    # Source whitespace between tags must not create blank lines between list items.
    assert html_to_text("<ul>\n  <li>A</li>\n  <li>B</li>\n</ul>\n<p>After</p>") == "- A\n- B\n\nAfter"
    assert html_to_text("<p>a<br><br>b</p>") == "a\n\nb"
    assert html_to_text("<span>one</span> <span>two</span>") == "one two"
    assert html_to_text("<p>wrapped\n   across   lines</p>") == "wrapped across lines"
    assert html_to_text("Plain text, no tags") == "Plain text, no tags"
    assert html_to_text("") == ""
    assert html_to_text("   \n  ") == ""
    # Already-unescaped HTML (no "&lt;") is parsed as-is, not unescaped a second time.
    assert html_to_text("<p>5 &lt; 6</p>") == "5 < 6"
    # Escaped HTML is unescaped first.
    assert html_to_text("&lt;p&gt;Hello &amp;amp; goodbye&lt;/p&gt;") == "Hello & goodbye"
    # Malformed markup never raises.
    assert "bold" in html_to_text("<p>unclosed <b>bold")
    html_to_text("<<>> <a href= <script>")


def test_missing_or_non_text_content_leaves_description_unknown() -> None:
    for content in (None, "", "   ", 123, ["x"], "<script>x</script>"):
        job = parse_job(TOKEN, detail_entry(content=content))
        assert job.description is None
    without_key = detail_entry()
    del without_key["content"]
    assert parse_job(TOKEN, without_key).description is None


def test_detail_must_match_the_requested_job() -> None:
    with pytest.raises(GreenhouseError, match="received job 1001"):
        serving(detail_entry()).client().get_job(TOKEN, 9999)


@pytest.mark.parametrize("raw", [[], "text", None, 5, {}, {"id": 1}, {"title": "x"}, {"id": 1, "title": " "}])
def test_unusable_job_detail_is_an_error(raw: object) -> None:
    with pytest.raises(GreenhouseError):
        parse_job(TOKEN, raw)


@pytest.mark.parametrize("job_id", ["abc", "", "12; DROP", "-5", "0", 0, -3, True, None, 1.5])
def test_invalid_job_ids_are_rejected_without_a_request(job_id: object) -> None:
    recorder = serving(detail_entry())

    with pytest.raises(GreenhouseError, match="Invalid Greenhouse job id"):
        recorder.client().get_job(TOKEN, job_id)  # type: ignore[arg-type]

    assert recorder.requests == []


@pytest.mark.parametrize(
    "token", ["", "   ", "../etc", "a b", "a/b", "-leading", "tok?x=1", "tok#frag", "é"]
)
def test_invalid_board_tokens_are_rejected_without_a_request(token: str) -> None:
    recorder = serving({"jobs": []})

    with pytest.raises(GreenhouseError, match="Invalid Greenhouse board token"):
        recorder.client().list_jobs(token)
    with pytest.raises(GreenhouseError, match="Invalid Greenhouse board token"):
        recorder.client().get_job(token, 1)

    assert recorder.requests == []


# ------------------------------------------------------------------ ids and URLs


def test_external_ids_are_stable_strings_across_listing_and_detail() -> None:
    from_int = parse_listing(TOKEN, listing_entry(id=1001))
    from_str = parse_listing(TOKEN, listing_entry(id="1001"))
    detail = parse_job(TOKEN, detail_entry())
    again = parse_job(TOKEN, detail_entry())

    assert from_int and from_str
    assert from_int.external_id == from_str.external_id == detail.external_id == again.external_id
    assert isinstance(detail.external_id, str) and detail.external_id == "1001"
    # The source and id together identify a job; different boards don't collide on a token.
    assert (detail.source, detail.external_id) == ("greenhouse", "1001")


@pytest.mark.parametrize(
    "value, expected",
    [
        ("https://boards.greenhouse.io/x/jobs/1?gh_jid=1", "https://boards.greenhouse.io/x/jobs/1?gh_jid=1"),
        ("  https://example.com/careers?gh_jid=9  ", "https://example.com/careers?gh_jid=9"),
        ("http://example.com/job", "http://example.com/job"),
        (None, None),
        ("", None),
        ("   ", None),
        ("/relative/path", None),
        ("javascript:alert(1)", None),
        ("ftp://example.com/job", None),
        ("example.com/job", None),
        (123, None),
    ],
)
def test_absolute_job_urls(value: object, expected: str | None) -> None:
    job = parse_job(TOKEN, detail_entry(absolute_url=value))

    assert job.url == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2026-10-27T14:11:12-04:00", "2026-10-27T18:11:12+00:00"),
        ("2026-10-27T14:11:12+00:00", "2026-10-27T14:11:12+00:00"),
        ("2026-10-27T14:11:12Z", "2026-10-27T14:11:12+00:00"),
        ("2026-10-27T14:11:12", None),  # no timezone: unknown, not guessed
        ("yesterday", None),
        ("", None),
        (None, None),
        (1730000000, None),
    ],
)
def test_posting_timestamps(value: object, expected: str | None) -> None:
    assert parse_job(TOKEN, detail_entry(first_published=value)).posted_at == expected


def test_missing_timestamps_and_company_stay_unknown() -> None:
    raw = detail_entry()
    for key in ("first_published", "updated_at", "company_name", "absolute_url"):
        del raw[key]

    job = parse_job(TOKEN, raw)

    assert (job.posted_at, job.updated_at, job.company, job.url) == (None, None, None, None)


# ------------------------------------------------------------------ salary


def pay_range(low: object, high: object, currency: object = "USD", title: str = "Annual Base Salary Range:") -> dict:
    return {"min_cents": low, "max_cents": high, "currency_type": currency, "title": title, "blurb": "<p>x</p>"}


def test_salary_from_pay_input_ranges_converts_cents() -> None:
    job = parse_job(TOKEN, detail_entry(pay_input_ranges=[pay_range(14_000_000, 18_500_000)]))

    assert job.salary == SalaryRange(140_000, 185_000, "USD")
    assert job.salary_source == "pay_input_ranges"
    assert job.salary_text == "$140,000 - $185,000 USD"


def test_multiple_pay_ranges_span_lowest_minimum_to_highest_maximum() -> None:
    ranges = [pay_range(15_000_000, 20_000_000), pay_range(13_000_000, 17_000_000)]

    job = parse_job(TOKEN, detail_entry(pay_input_ranges=ranges))

    assert job.salary == SalaryRange(130_000, 200_000, "USD")


def test_usd_wins_over_other_currencies() -> None:
    ranges = [pay_range(9_000_000, 11_000_000, "GBP"), pay_range(12_000_000, 15_000_000, "usd")]

    assert parse_job(TOKEN, detail_entry(pay_input_ranges=ranges)).salary == SalaryRange(
        120_000, 150_000, "USD"
    )


def test_non_usd_salary_is_reported_in_its_own_currency() -> None:
    job = parse_job(TOKEN, detail_entry(pay_input_ranges=[pay_range(7_000_000, 9_000_000, "GBP")]))

    assert job.salary == SalaryRange(70_000, 90_000, "GBP")
    assert job.salary_text == "70,000 - 90,000 GBP"


def test_partial_pay_ranges_keep_what_is_known() -> None:
    only_min = parse_job(TOKEN, detail_entry(pay_input_ranges=[pay_range(12_000_000, None)]))
    only_max = parse_job(TOKEN, detail_entry(pay_input_ranges=[pay_range(None, 15_000_000)]))
    no_currency = parse_job(TOKEN, detail_entry(pay_input_ranges=[pay_range(12_000_000, 15_000_000, None)]))

    assert only_min.salary == SalaryRange(120_000, None, "USD") and only_min.salary_text == "from $120,000 USD"
    assert only_max.salary == SalaryRange(None, 150_000, "USD") and only_max.salary_text == "up to $150,000 USD"
    assert no_currency.salary == SalaryRange(120_000, 150_000, None)
    assert no_currency.salary_text == "120,000 - 150,000"


@pytest.mark.parametrize(
    "ranges",
    [
        [pay_range(4_500, 6_000, title="Hourly Pay Range")],  # hourly
        [pay_range(1_000_000, 1_500_000, title="Monthly Salary")],  # monthly
        [pay_range(5_000, 8_000)],  # $50-$80: implausible as annual pay
        [pay_range(900_000_000, 950_000_000)],  # implausibly large
        [pay_range(18_000_000, 12_000_000)],  # reversed
        [pay_range("120000", "150000")],  # strings, not cents
        [pay_range(True, False)],  # booleans
        [pay_range(None, None)],  # nothing known
        ["not a dict", None, 5],
        [],
        None,
        "oops",
        {"min_cents": 1},
    ],
)
def test_unusable_pay_ranges_yield_no_salary(ranges: object) -> None:
    raw = detail_entry(pay_input_ranges=ranges, content=None)  # no description to fall back on

    job = parse_job(TOKEN, raw)

    assert (job.salary, job.salary_source, job.salary_text) == (None, None, None)


def test_pay_ranges_are_absent_unless_requested_and_the_description_is_the_fallback() -> None:
    raw = detail_entry()  # no pay_input_ranges key, but the description holds a range

    job = parse_job(TOKEN, raw)

    assert job.salary == SalaryRange(140_000, 185_000, "USD")
    assert job.salary_source == "description"
    assert job.salary_text == "$140,000 - $185,000 USD"


def test_structured_pay_ranges_take_precedence_over_description_text() -> None:
    job = parse_job(TOKEN, detail_entry(pay_input_ranges=[pay_range(10_000_000, 12_000_000)]))

    assert job.salary == SalaryRange(100_000, 120_000, "USD")
    assert job.salary_source == "pay_input_ranges"


def test_unusable_pay_ranges_fall_back_to_the_description() -> None:
    job = parse_job(TOKEN, detail_entry(pay_input_ranges=[pay_range(4_500, 6_000, title="Hourly")]))

    assert job.salary_source == "description"
    assert job.salary == SalaryRange(140_000, 185_000, "USD")


def test_no_salary_anywhere_stays_unknown() -> None:
    job = parse_job(TOKEN, detail_entry(content=html.escape("<p>We offer competitive pay.</p>")))

    assert (job.salary, job.salary_source, job.salary_text) == (None, None, None)


# ------------------------------------------------------------------ locations and review flag


@pytest.mark.parametrize(
    "location, offices, verdict, flags",
    [
        ("San Francisco, CA • New York, NY • United States", [], LocationVerdict.US, ()),
        ("Remote - US", [], LocationVerdict.US, ()),
        ("London, UK", [], LocationVerdict.NON_US, ()),
        ("Remote", [], LocationVerdict.AMBIGUOUS, (ReviewFlag.LOCATION_UNCONFIRMED,)),
        ("Hybrid", [], LocationVerdict.AMBIGUOUS, (ReviewFlag.LOCATION_UNCONFIRMED,)),
        (None, [], LocationVerdict.AMBIGUOUS, (ReviewFlag.LOCATION_UNCONFIRMED,)),
        # Office names help when the location text is vague.
        ("Hybrid", ["Austin"], LocationVerdict.US, ()),
        (None, ["US", "Canada"], LocationVerdict.US, ()),
        # Non-US only when every listed place is clearly non-US; a vague one keeps it for review.
        ("In-Office", ["London"], LocationVerdict.AMBIGUOUS, (ReviewFlag.LOCATION_UNCONFIRMED,)),
        ("Berlin, Germany", ["London"], LocationVerdict.NON_US, ()),
    ],
)
def test_location_verdict_and_review_flag(
    location: str | None, offices: list[str], verdict: LocationVerdict, flags: tuple
) -> None:
    raw = detail_entry(
        location={"name": location} if location is not None else None,
        offices=[{"name": name} for name in offices],
    )

    job = parse_job(TOKEN, raw)

    assert job.location == location
    assert job.offices == tuple(offices)
    assert job.location_verdict is verdict
    assert job.review_flags == flags


def test_malformed_location_and_office_data_is_ignored() -> None:
    raw = detail_entry(location="Austin", offices=[{"id": 1}, "x", None, {"name": " "}, {"name": "Denver"}])

    job = parse_job(TOKEN, raw)

    assert job.location is None  # a bare string is not the documented shape
    assert job.offices == ("Denver",)


def test_discovered_job_feeds_the_pure_filters() -> None:
    prefs = JobPreferences(job_titles=["Software Engineer"], minimum_salary=100_000)
    good = parse_job(TOKEN, detail_entry())
    unknown_company = parse_job(TOKEN, detail_entry(company_name=None))
    senior = parse_job(TOKEN, detail_entry(title="Senior Software Engineer"))
    abroad = parse_job(TOKEN, detail_entry(location={"name": "Berlin, Germany"}, offices=[]))

    assert evaluate(good.to_filter_candidate(), prefs).keep
    assert unknown_company.to_filter_candidate().company == TOKEN  # falls back to the board token
    assert evaluate(senior.to_filter_candidate(), prefs).reasons == (DropReason.SENIOR_TITLE,)
    assert evaluate(abroad.to_filter_candidate(), prefs).reasons == (DropReason.NON_US_LOCATION,)


def test_listing_feeds_the_cheap_prefilter_without_salary_or_offices() -> None:
    prefs = JobPreferences(job_titles=["Software Engineer"])
    listing = parse_listing(TOKEN, listing_entry(location={"name": "Remote"}))

    assert listing is not None
    candidate = listing.to_filter_candidate()
    assert candidate.salary is None
    result = evaluate(candidate, prefs)
    assert result.keep and result.flags == (ReviewFlag.LOCATION_UNCONFIRMED,)


# ------------------------------------------------------------------ HTTP failures


def test_404_means_the_board_or_job_was_not_found() -> None:
    recorder = serving(NOT_FOUND, status=404)

    with pytest.raises(NotFoundError):
        recorder.client().list_jobs("no-such-board")
    with pytest.raises(NotFoundError):
        recorder.client().get_job(TOKEN, 123)
    assert issubclass(NotFoundError, GreenhouseError)  # one except clause covers both


@pytest.mark.parametrize("status", [400, 401, 403, 500, 502, 503, 504, 301, 302])
def test_other_http_errors_are_greenhouse_errors_but_not_not_found(status: int) -> None:
    recorder = Recorder(lambda request: httpx.Response(status, text="nope"))

    with pytest.raises(GreenhouseError, match=f"HTTP {status}") as excinfo:
        recorder.client().list_jobs(TOKEN)

    assert not isinstance(excinfo.value, NotFoundError)


def test_rate_limiting_is_reported_clearly() -> None:
    recorder = Recorder(lambda request: httpx.Response(429, headers={"Retry-After": "30"}))

    with pytest.raises(GreenhouseError, match="rate limiting"):
        recorder.client().list_jobs(TOKEN)


def test_timeouts_become_greenhouse_errors() -> None:
    request = httpx.Request("GET", "https://boards-api.greenhouse.io/")
    for error in (
        httpx.ReadTimeout("slow", request=request),
        httpx.ConnectTimeout("slow", request=request),
        httpx.PoolTimeout("busy", request=request),
    ):
        with pytest.raises(GreenhouseError, match="timed out after 20s"):
            failing_with(error).client().list_jobs(TOKEN)
    with pytest.raises(GreenhouseError, match="timed out"):
        failing_with(httpx.ReadTimeout("slow", request=request)).client().get_job(TOKEN, 1)


def test_network_failures_become_greenhouse_errors() -> None:
    request = httpx.Request("GET", "https://boards-api.greenhouse.io/")
    for error in (
        httpx.ConnectError("dns failure", request=request),
        httpx.ReadError("reset", request=request),
        httpx.RemoteProtocolError("bad", request=request),
        httpx.TooManyRedirects("loop", request=request),
    ):
        with pytest.raises(GreenhouseError, match="Network error") as excinfo:
            failing_with(error).client().list_jobs(TOKEN)
        assert not isinstance(excinfo.value, NotFoundError)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>Maintenance</html>"),
        httpx.Response(200, text=""),
        httpx.Response(200, text='{"jobs": [unterminated'),
        httpx.Response(200, content=b"\xff\xfe\x00bad bytes"),
    ],
)
def test_invalid_json_is_a_greenhouse_error(response: httpx.Response) -> None:
    recorder = Recorder(lambda request: response)

    with pytest.raises(GreenhouseError, match="Invalid JSON"):
        recorder.client().list_jobs(TOKEN)
    with pytest.raises(GreenhouseError, match="Invalid JSON"):
        recorder.client().get_job(TOKEN, 1)


def test_one_bad_board_does_not_stop_the_next() -> None:
    """The pattern the discovery service will rely on: catch GreenhouseError per board."""

    def respond(request: httpx.Request) -> httpx.Response:
        if "/missing/" in str(request.url):
            return json_response(NOT_FOUND, 404)
        if "/broken/" in str(request.url):
            return httpx.Response(200, text="not json")
        return json_response({"jobs": [listing_entry()]})

    client = Recorder(respond).client()
    results: dict[str, object] = {}
    for token in ("missing", "broken", "bad token!", TOKEN):
        try:
            results[token] = client.list_jobs(token)
        except GreenhouseError as exc:
            results[token] = exc

    assert isinstance(results["missing"], NotFoundError)
    assert isinstance(results["broken"], GreenhouseError)
    assert isinstance(results["bad token!"], GreenhouseError)
    assert isinstance(results[TOKEN], BoardListing) and len(results[TOKEN].jobs) == 1  # type: ignore[union-attr]


# ------------------------------------------------------------------ request hygiene


def test_requests_identify_the_client_and_set_explicit_timeouts() -> None:
    recorder = serving({"jobs": []})

    recorder.client().list_jobs(TOKEN)

    (request,) = recorder.requests
    assert request.headers["User-Agent"] == USER_AGENT
    assert "local-job-agent" in USER_AGENT and "python-httpx" not in USER_AGENT
    assert request.headers["Accept"] == "application/json"
    timeout = request.extensions["timeout"]
    assert timeout == {"connect": 10.0, "read": 20.0, "write": 20.0, "pool": 20.0}


def test_timeout_user_agent_and_base_url_are_configurable() -> None:
    recorder = serving({"jobs": []})

    recorder.client(timeout=5, user_agent="my-agent/9", base_url="https://example.test/api/").list_jobs(TOKEN)

    (request,) = recorder.requests
    assert request.headers["User-Agent"] == "my-agent/9"
    assert request.extensions["timeout"]["read"] == 5.0
    assert request.extensions["timeout"]["connect"] == 5.0  # never longer than the overall timeout
    assert str(request.url) == f"https://example.test/api/{TOKEN}/jobs"


def test_requests_are_get_only_and_redirects_are_not_followed() -> None:
    recorder = Recorder(lambda request: httpx.Response(302, headers={"Location": "https://evil.example/"}))

    with pytest.raises(GreenhouseError, match="HTTP 302"):
        recorder.client().list_jobs(TOKEN)

    assert [request.method for request in recorder.requests] == ["GET"]  # nothing followed


def test_default_client_is_created_and_closed_without_any_request() -> None:
    with GreenhouseClient() as client:
        assert not client._client.is_closed
    assert client._client.is_closed  # a client the object created is closed on exit


def test_an_injected_client_is_left_open() -> None:
    injected = httpx.Client(transport=httpx.MockTransport(lambda request: json_response({"jobs": []})))

    with GreenhouseClient(injected) as client:
        client.list_jobs(TOKEN)

    assert not injected.is_closed  # the caller owns it
    injected.close()


def test_responses_are_json_serializable_data_not_http_objects() -> None:
    """Mapped jobs hold plain values only (no httpx types leak out of the client)."""
    job = parse_job(TOKEN, detail_entry(pay_input_ranges=[pay_range(14_000_000, 18_500_000)]))

    assert json.dumps(job.salary.__dict__) and isinstance(job.description, str)
