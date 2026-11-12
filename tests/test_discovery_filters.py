"""Tests for the pure discovery filters. Synthetic data only: no HTTP, no database."""

import pytest

from src.discovery.filters import (
    DropReason,
    JobCandidate,
    LocationVerdict,
    ReviewFlag,
    SalaryRange,
    classify_location,
    evaluate,
    is_excluded_company,
    parse_salary_text,
    salary_below_minimum,
    title_drop_reasons,
)
from src.models import JobPreferences

# Same shape as a typical software-engineering preference list.
TITLES = [
    "Software Engineer",
    "Software Engineer I",
    "Software Engineer II",
    "Software Developer",
    "Backend Software Engineer",
    "Full Stack Software Engineer",
    "Frontend Software Engineer",
    "Platform Engineer",
    "Infrastructure Engineer",
    "Systems Software Engineer",
]


@pytest.fixture
def prefs() -> JobPreferences:
    return JobPreferences(job_titles=TITLES, minimum_salary=100_000, salary_currency="USD")


# ------------------------------------------------------------------------------- titles


@pytest.mark.parametrize(
    "title",
    [
        "Software Engineer",
        "Software Engineer I",
        "Software Engineer II",  # mid-level is wanted
        "Software Engineer, Backend",
        "Backend Engineer",
        "Backend Software Engineer",
        "Full Stack Engineer",
        "Full-Stack Developer",
        "Fullstack Software Engineer",
        "Frontend Engineer",
        "Platform Engineer",
        "Infrastructure Engineer",
        "Systems Software Engineer",
        "Software Development Engineer",
        "Software Developer",
        "New Grad Software Engineer",
        "Software Engineer, Early Career",
        "Software Engineer - Internal Tools",  # "Internal" is not "intern"
        "Software Engineer, Headless Commerce",  # "Headless" is not "head"
        "Software Engineering, Payments",
        "Software Engineer 2",
    ],
)
def test_entry_and_mid_level_engineering_titles_are_kept(title: str) -> None:
    assert title_drop_reasons(title, TITLES) == []


@pytest.mark.parametrize(
    "title",
    [
        "Senior Software Engineer",
        "Sr. Software Engineer",
        "Sr Backend Engineer",
        "Staff Software Engineer",
        "Principal Software Engineer",
        "Lead Software Engineer",
        "Tech Lead, Platform Engineer",
        "Software Engineering Manager",
        "Engineering Manager, Platform",
        "Director of Software Engineering",
        "Head of Platform Engineering",
        "Software Architect",
        "Distinguished Software Engineer",
        "VP, Software Engineering",
        "Software Engineer III",
        "Software Engineer IV",
        "Software Engineer V",
        "Software Engineer 3",
        "SDE 4",
        "Software Engineer, Level 5",
    ],
)
def test_senior_titles_are_dropped(title: str) -> None:
    assert DropReason.SENIOR_TITLE in title_drop_reasons(title, TITLES)


@pytest.mark.parametrize(
    "title",
    [
        "Software Engineering Intern",
        "Software Engineer Internship",
        "Software Engineer Intern, Summer",
        "Software Engineering Co-op",
    ],
)
def test_internships_are_dropped(title: str) -> None:
    assert DropReason.INTERNSHIP in title_drop_reasons(title, TITLES)


@pytest.mark.parametrize(
    "title",
    [
        "Data Scientist",
        "Sales Engineer",
        "Hardware Engineer",
        "Data Engineer",  # not in this preference list
        "Security Engineer",
        "Account Executive",
        "Recruiter, Engineering",
    ],
)
def test_titles_outside_the_preferences_are_dropped(title: str) -> None:
    assert title_drop_reasons(title, TITLES) == [DropReason.TITLE_NOT_MATCHING]


def test_a_title_can_fail_for_several_reasons() -> None:
    assert title_drop_reasons("Senior Data Scientist", TITLES) == [
        DropReason.SENIOR_TITLE,
        DropReason.TITLE_NOT_MATCHING,
    ]


def test_without_title_preferences_only_seniority_rules_apply() -> None:
    assert title_drop_reasons("Data Scientist", []) == []
    assert title_drop_reasons("Staff Data Scientist", []) == [DropReason.SENIOR_TITLE]


# ---------------------------------------------------------------------------- locations


@pytest.mark.parametrize(
    "location",
    [
        "San Francisco, CA",
        "New York, NY • United States",
        "Remote - US",
        "Remote, United States",
        "United States (Remote)",
        "US-Remote",
        "Remote, USA",
        "Austin, Texas",
        "Seattle",
        "Chicago ",
        "SF, NYC, CHI, ATL, SEA",
        "Washington, DC",
        "Dublin, OH",  # Ohio, not Ireland
        "Bloomington, Indiana",  # Indiana, not India
        "Albuquerque, New Mexico",  # New Mexico, not Mexico
        "San Francisco, CA • New York, NY • United States",
    ],
)
def test_us_locations(location: str) -> None:
    assert classify_location(location) is LocationVerdict.US


@pytest.mark.parametrize(
    "location",
    [
        "London, UK",
        "London, England",
        "Bangalore, India",
        "Toronto, ON, CA",  # CA = Canada here
        "Remote, Canada",
        "Berlin, Germany; Paris, France",
        "Remote - EMEA",
        "Sydney",
        "Mexico City, Mexico",
        "Remote, Canada; Remote, Poland; Remote, United Kingdom",
    ],
)
def test_clearly_non_us_locations(location: str) -> None:
    assert classify_location(location) is LocationVerdict.NON_US


@pytest.mark.parametrize(
    "location",
    [None, "", "   ", "Remote", "Hybrid", "In-Office", "Multiple Locations", "Anywhere",
     "Springfield", "Remote - Americas"],
)  # fmt: skip
def test_ambiguous_locations(location: str | None) -> None:
    assert classify_location(location) is LocationVerdict.AMBIGUOUS


@pytest.mark.parametrize(
    "location, expected",
    [
        # One US option is enough, however the options are separated.
        ("Remote, Canada; Remote, United States", LocationVerdict.US),
        ("Boston, MA; London, UK", LocationVerdict.US),
        ("London, UK / New York, NY", LocationVerdict.US),
        ("California, USA, Remote; New York, USA, Remote", LocationVerdict.US),
        ("Remote (US or Canada)", LocationVerdict.US),
        # Non-US only when every option is clearly non-US.
        ("Toronto, Canada | Dublin, Ireland", LocationVerdict.NON_US),
        # An unknown or bare-Remote option keeps the posting for review.
        ("Remote; London, UK", LocationVerdict.AMBIGUOUS),
        ("Springfield; Berlin, Germany", LocationVerdict.AMBIGUOUS),
    ],
)
def test_multiple_locations(location: str, expected: LocationVerdict) -> None:
    assert classify_location(location) is expected


# ------------------------------------------------------------------------------ salary


def test_parse_dollar_range_with_commas() -> None:
    parsed = parse_salary_text("The pay range for this role is $120,000 - $150,000 USD per year.")
    assert parsed == SalaryRange(120_000, 150_000, "USD")


def test_parse_k_suffix_and_en_dash() -> None:
    assert parse_salary_text("Salary: $90k–$110k") == SalaryRange(90_000, 110_000, "USD")
    assert parse_salary_text("Compensation: $120 - 150k") == SalaryRange(120_000, 150_000, "USD")


def test_parse_currency_code_forms() -> None:
    assert parse_salary_text("Base salary range: USD 130,000 to 160,000") == SalaryRange(
        130_000, 160_000, "USD"
    )
    assert parse_salary_text("Base salary range: 130,000 - 160,000 USD") == SalaryRange(
        130_000, 160_000, "USD"
    )


def test_parse_greenhouse_style_html_with_entities() -> None:
    html_text = (
        "<p><strong>Pay Range</strong></p><div class=\"pay-range\">"
        "<span>$140,000</span><span class=\"divider\">&mdash;</span>"
        "<span>$185,000 USD</span></div>"
    )
    assert parse_salary_text(html_text) == SalaryRange(140_000, 185_000, "USD")


def test_parse_multiple_tiers_spans_lowest_to_highest() -> None:
    text = (
        "Pay range: $150,000 - $200,000 in San Francisco; "
        "$130,000 - $170,000 elsewhere in the US."
    )
    assert parse_salary_text(text) == SalaryRange(130_000, 200_000, "USD")


def test_parse_non_usd_is_reported_with_its_currency() -> None:
    assert parse_salary_text("Salary: £70,000 - £90,000") == SalaryRange(70_000, 90_000, "GBP")
    assert parse_salary_text("Salary: CA$90,000 - CA$110,000") == SalaryRange(
        90_000, 110_000, "CAD"
    )


def test_parse_prefers_usd_when_several_currencies_appear() -> None:
    text = "Salary range $120,000 - $140,000 (US) or CA$150,000 - CA$170,000 (Canada)."
    assert parse_salary_text(text) == SalaryRange(120_000, 140_000, "USD")


def test_parse_decodes_entities_that_remain_after_unescaping_the_html() -> None:
    """Real Greenhouse text: the markup is escaped once and still holds "&mdash;"."""
    escaped = (
        "&lt;p&gt;Pay Range&lt;/p&gt;&lt;div&gt;&lt;span&gt;$153,000&lt;/span&gt;"
        "&lt;span&gt;&amp;mdash;&lt;/span&gt;&lt;span&gt;$296,000 USD&lt;/span&gt;&lt;/div&gt;"
    )
    assert parse_salary_text(escaped) == SalaryRange(153_000, 296_000, "USD")
    assert parse_salary_text("Pay range: $153,000 &mdash; $296,000 USD") == SalaryRange(
        153_000, 296_000, "USD"
    )


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "We offer competitive pay.",
        "Compensation: $45 - $60 per hour",  # hourly
        "Pay: $45 - $60/hr",
        "Relocation stipend $1,000 - $2,000",  # not an annual salary
        "Equity grants of $20,000 - $40,000 vest over four years",  # no pay wording
        "Office space 5,000 - 20,000 sq ft",  # no currency
        "Salary range $150,000 - $100,000",  # malformed (reversed)
        "A single figure like $150,000 base salary",  # not a range
        "Founded in 2010 - 2015 saw rapid growth",
    ],
)
def test_parse_ignores_non_salary_text(text: str | None) -> None:
    assert parse_salary_text(text) is None


@pytest.mark.parametrize(
    "salary, expected",
    [
        (SalaryRange(70_000, 90_000, "USD"), True),  # below threshold
        (SalaryRange(None, 99_999, "USD"), True),  # only a ceiling, below
        (SalaryRange(90_000, 110_000, "USD"), False),  # overlaps the threshold
        (SalaryRange(80_000, 100_000, "USD"), False),  # ceiling exactly at threshold
        (SalaryRange(100_000, 130_000, "USD"), False),  # starts at threshold
        (SalaryRange(120_000, 150_000, "USD"), False),  # above threshold
        (None, False),  # unknown
        (SalaryRange(None, None, "USD"), False),  # empty
        (SalaryRange(90_000, None, "USD"), False),  # no ceiling known
        (SalaryRange(50_000, 60_000, "GBP"), False),  # other currency: can't compare
        (SalaryRange(50_000, 60_000, None), False),  # unknown currency
        (SalaryRange(50_000, 60_000, "usd"), True),  # currency compared case-insensitively
        (SalaryRange(90_000, 50_000, "USD"), False),  # malformed: min above max
        (SalaryRange(-5.0, -1.0, "USD"), False),  # malformed: negative
        (SalaryRange(1.0, float("nan"), "USD"), False),  # malformed: NaN
        (SalaryRange(1.0, float("inf"), "USD"), False),  # malformed: infinite
    ],
)
def test_salary_below_minimum(salary: SalaryRange | None, expected: bool) -> None:
    assert salary_below_minimum(salary, 100_000, "USD") is expected


def test_salary_filter_is_off_without_a_minimum() -> None:
    assert salary_below_minimum(SalaryRange(10_000, 20_000, "USD"), None, "USD") is False


def test_salary_filter_uses_the_preferred_currency() -> None:
    assert salary_below_minimum(SalaryRange(50_000, 60_000, "CAD"), 100_000, "CAD") is True
    assert salary_below_minimum(SalaryRange(50_000, 60_000, "USD"), 100_000, "CAD") is False


# ------------------------------------------------------------------- excluded companies


@pytest.mark.parametrize(
    "company, excluded, expected",
    [
        ("Acme", ["Acme"], True),
        ("ACME", ["acme"], True),  # case-insensitive
        ("Acme, Inc.", ["Acme"], True),  # suffix ignored
        ("Acme", ["The Acme Company LLC"], True),
        ("Acme Labs", ["Acme"], False),  # a different company
        ("Metaverse Games", ["Meta"], False),  # no substring matching
        ("Acme", [], False),  # nothing excluded
        ("Acme", ["Globex", "Initech"], False),
        ("", ["Acme"], False),
        ("Inc.", ["LLC"], False),  # names that are only suffixes never match
    ],
)
def test_excluded_companies(company: str, excluded: list[str], expected: bool) -> None:
    assert is_excluded_company(company, excluded) is expected


# ------------------------------------------------------------------------------ combined


def candidate(**overrides: object) -> JobCandidate:
    values: dict[str, object] = {
        "company": "Acme",
        "title": "Software Engineer II",
        "location": "Austin, TX",
        "salary": SalaryRange(120_000, 150_000, "USD"),
    }
    values.update(overrides)
    return JobCandidate(**values)  # type: ignore[arg-type]


def test_a_good_job_is_kept_without_flags(prefs: JobPreferences) -> None:
    result = evaluate(candidate(), prefs)

    assert result.keep and result.reasons == () and result.flags == ()


def test_unknown_salary_is_kept(prefs: JobPreferences) -> None:
    assert evaluate(candidate(salary=None), prefs).keep


def test_salary_overlapping_the_minimum_is_kept(prefs: JobPreferences) -> None:
    assert evaluate(candidate(salary=SalaryRange(90_000, 115_000, "USD")), prefs).keep


def test_ambiguous_location_is_kept_and_flagged(prefs: JobPreferences) -> None:
    for location in ("Remote", None, "Hybrid"):
        result = evaluate(candidate(location=location), prefs)
        assert result.keep and result.flags == (ReviewFlag.LOCATION_UNCONFIRMED,)


def test_non_us_location_is_dropped_without_flags(prefs: JobPreferences) -> None:
    result = evaluate(candidate(location="London, UK"), prefs)

    assert not result.keep
    assert result.reasons == (DropReason.NON_US_LOCATION,)
    assert result.flags == ()


def test_low_salary_is_dropped(prefs: JobPreferences) -> None:
    result = evaluate(candidate(salary=SalaryRange(70_000, 90_000, "USD")), prefs)

    assert result.reasons == (DropReason.SALARY_BELOW_MINIMUM,)


def test_senior_title_is_dropped(prefs: JobPreferences) -> None:
    assert evaluate(candidate(title="Staff Software Engineer"), prefs).reasons == (
        DropReason.SENIOR_TITLE,
    )


def test_internship_is_dropped(prefs: JobPreferences) -> None:
    assert evaluate(candidate(title="Software Engineering Intern"), prefs).reasons == (
        DropReason.INTERNSHIP,
    )


def test_excluded_company_is_dropped(prefs: JobPreferences) -> None:
    prefs = prefs.model_copy(update={"excluded_companies": ["acme inc"]})

    assert evaluate(candidate(), prefs).reasons == (DropReason.EXCLUDED_COMPANY,)


def test_all_reasons_are_reported_in_a_fixed_order(prefs: JobPreferences) -> None:
    prefs = prefs.model_copy(update={"excluded_companies": ["Acme"]})
    result = evaluate(
        candidate(
            title="Senior Data Scientist",
            location="Berlin, Germany",
            salary=SalaryRange(60_000, 80_000, "USD"),
        ),
        prefs,
    )

    assert result.reasons == (
        DropReason.EXCLUDED_COMPANY,
        DropReason.SENIOR_TITLE,
        DropReason.TITLE_NOT_MATCHING,
        DropReason.NON_US_LOCATION,
        DropReason.SALARY_BELOW_MINIMUM,
    )
    assert not result.keep


def test_dropped_jobs_carry_no_review_flags(prefs: JobPreferences) -> None:
    result = evaluate(candidate(title="Principal Engineer", location="Remote"), prefs)

    assert not result.keep and result.flags == ()


def test_prefilter_without_salary_matches_final_decision_for_other_rules(
    prefs: JobPreferences,
) -> None:
    """Running evaluate() before the salary is known is a safe pre-filter."""
    for title, location in [("Software Engineer", "Seattle, WA"), ("Staff Engineer", "Seattle, WA"),
                            ("Software Engineer", "Paris, France")]:  # fmt: skip
        early = evaluate(candidate(title=title, location=location, salary=None), prefs)
        final = evaluate(candidate(title=title, location=location), prefs)
        assert early.keep == final.keep


def test_no_salary_filtering_when_minimum_salary_is_unset() -> None:
    prefs = JobPreferences(job_titles=TITLES)  # minimum_salary=None

    assert evaluate(candidate(salary=SalaryRange(10_000, 20_000, "USD")), prefs).keep


def test_text_parsing_and_evaluation_work_together(prefs: JobPreferences) -> None:
    low = parse_salary_text("Pay range: $60,000 - $80,000 per year")
    ok = parse_salary_text("Pay range: $90,000 - $120,000 per year")

    assert not evaluate(candidate(salary=low), prefs).keep
    assert evaluate(candidate(salary=ok), prefs).keep
