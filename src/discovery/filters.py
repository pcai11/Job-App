"""Pure filters that decide whether a discovered job is worth saving.

Nothing here does I/O: no HTTP, no database, no files. Every function takes plain
values and returns a plain result, so each rule can be tested on its own.

Design principle: **drop only on positive evidence.** A job is dropped when the
data clearly says it doesn't fit (a senior title, a clearly non-US location, a
stated salary ceiling below the minimum). Anything unknown, ambiguous, malformed,
or in an unexpected currency is kept, and ambiguous locations are flagged so a
person reviews them.

Reused from the existing preferences (schema unchanged): ``job_titles``,
``excluded_companies``, ``minimum_salary`` and ``salary_currency``. The location
rule is fixed to "United States" as requested; ``locations``, ``work_arrangements``,
``seniority`` and ``exclusion_criteria`` are not interpreted here.
"""

from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass
from enum import StrEnum

from src.models import JobPreferences


class DropReason(StrEnum):
    EXCLUDED_COMPANY = "excluded_company"
    SENIOR_TITLE = "senior_title"
    INTERNSHIP = "internship"
    TITLE_NOT_MATCHING = "title_not_matching"
    NON_US_LOCATION = "non_us_location"
    SALARY_BELOW_MINIMUM = "salary_below_minimum"


class ReviewFlag(StrEnum):
    LOCATION_UNCONFIRMED = "location_unconfirmed"


class LocationVerdict(StrEnum):
    US = "us"
    NON_US = "non_us"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class SalaryRange:
    """An annual salary range in whole currency units. Any field may be unknown."""

    minimum: float | None = None
    maximum: float | None = None
    currency: str | None = None


@dataclass(frozen=True)
class JobCandidate:
    """The facts the filters need about one posting."""

    company: str
    title: str
    location: str | None = None
    salary: SalaryRange | None = None


@dataclass(frozen=True)
class FilterResult:
    #: Why the job was dropped, in a fixed order. Empty means keep.
    reasons: tuple[DropReason, ...] = ()
    #: Things a person should double-check on a kept job.
    flags: tuple[ReviewFlag, ...] = ()

    @property
    def keep(self) -> bool:
        return not self.reasons


# --------------------------------------------------------------------------- companies

_COMPANY_SUFFIXES = {"inc", "llc", "ltd", "corp", "corporation", "co", "company", "the"}


def _company_key(name: str) -> tuple[str, ...]:
    words = re.sub(r"[^a-z0-9]+", " ", name.lower()).split()
    return tuple(word for word in words if word not in _COMPANY_SUFFIXES)


def is_excluded_company(company: str, excluded: list[str]) -> bool:
    """Whole-name match, ignoring case, punctuation and "Inc"/"LLC"-style suffixes.

    "Acme, Inc." matches an excluded "acme", but "Metaverse" does not match "Meta".
    """
    key = _company_key(company)
    return bool(key) and any(key == _company_key(name) for name in excluded)


# --------------------------------------------------------------------------- titles

_INTERNSHIP = re.compile(r"\b(?:intern|interns|internship|co-?op|apprentice(?:ship)?)\b", re.I)

# Clearly senior (or non-individual-contributor) titles.
_SENIOR = re.compile(
    r"\b(?:senior|sr|snr|staff|principal|lead|manager|director|head|architect|"
    r"distinguished|fellow|vp|vice president)\b",
    re.I,
)
# Level III and above: "Software Engineer III", "SDE IV", "Engineer 3", "Level 4".
# Level I and II (mid-level at most) are deliberately allowed.
_LEVEL_ROMAN = re.compile(r"\b(?:iii|iv|v|vi|vii|viii)\b", re.I)
_LEVEL_NUMBER = re.compile(
    r"\b(?:engineer|developer|swe|sde|programmer)\s*,?\s*(?:level\s*)?[3-9]\b|\blevel\s*[3-9]\b",
    re.I,
)

# Words in a preference title that describe seniority rather than the role.
_LEVEL_WORDS = {"i", "ii", "1", "2", "junior", "jr", "entry", "mid", "level"}
_ENGINEER_WORDS = {"engineer", "engineers", "engineering", "developer", "developers"}
# A preference's "software" is satisfied by these too, so "Backend Engineer" matches
# the preference "Backend Software Engineer".
_IMPLIES_SOFTWARE = {"software", "backend", "frontend", "fullstack", "platform", "infrastructure"}


def _title_tokens(title: str) -> set[str]:
    text = re.sub(r"full[\s-]*stack", "fullstack", title.lower())
    tokens = re.findall(r"[a-z0-9]+", text)
    return {"engineer" if token in _ENGINEER_WORDS else token for token in tokens}


def _matches_preference(title_tokens: set[str], preference: str) -> bool:
    wanted = _title_tokens(preference) - _LEVEL_WORDS
    if not wanted:
        return False
    for token in wanted:
        if token == "software":
            if not title_tokens & _IMPLIES_SOFTWARE:
                return False
        elif token not in title_tokens:
            return False
    return True


def title_drop_reasons(title: str, preference_titles: list[str]) -> list[DropReason]:
    """Reasons a title is unsuitable; empty when it fits entry- to mid-level SWE roles.

    With no title preferences configured, only the seniority/internship rules apply.
    """
    reasons: list[DropReason] = []
    if _INTERNSHIP.search(title):
        reasons.append(DropReason.INTERNSHIP)
    if _SENIOR.search(title) or _LEVEL_ROMAN.search(title) or _LEVEL_NUMBER.search(title):
        reasons.append(DropReason.SENIOR_TITLE)
    if preference_titles:
        tokens = _title_tokens(title)
        if not any(_matches_preference(tokens, preference) for preference in preference_titles):
            reasons.append(DropReason.TITLE_NOT_MATCHING)
    return reasons


# --------------------------------------------------------------------------- location

_STATE_CODES = (
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ "
    "NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC"
).split()
_STATE_NAMES = (
    "alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|hawaii|"
    "idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|"
    "michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|"
    "new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|"
    "rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|"
    "west virginia|wisconsin|wyoming|district of columbia"
)
# Cities that are (for practical purposes) only in the US, so a bare "Chicago" counts.
_US_CITIES = (
    "san francisco|new york|nyc|seattle|los angeles|chicago|boston|austin|denver|atlanta|"
    "san jose|san diego|portland|miami|dallas|houston|philadelphia|phoenix|minneapolis|"
    "pittsburgh|raleigh|salt lake city|nashville|detroit|brooklyn|palo alto|mountain view|"
    "menlo park|sunnyvale|redmond|bellevue"
)
_US_WORDS = re.compile(
    r"(?<![A-Za-z])(?:united states|usa|u\.s\.a?)(?![A-Za-z])|\b(?:%s|%s)\b"
    % (_STATE_NAMES, _US_CITIES),
    re.I,
)
# Upper case only, so the word "us" or the abbreviation in "Boston, ma" don't count.
_US_CASE_SENSITIVE = re.compile(
    r"(?<![A-Za-z])(?:US|SF)(?![A-Za-z])|,\s*(?:%s)(?![A-Za-z])" % "|".join(_STATE_CODES)
)

# "Toronto, ON, CA": here CA is Canada, not California.
_CANADIAN_PROVINCE_CA = re.compile(r"(?<![A-Za-z])(?:AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT),?\s*CA(?![A-Za-z])")

_NON_US_WORDS = re.compile(
    r"\b(?:canada|united kingdom|england|scotland|wales|ireland|india|germany|france|spain|"
    r"portugal|poland|netherlands|belgium|sweden|norway|denmark|finland|switzerland|austria|"
    r"italy|israel|brazil|mexico|argentina|colombia|chile|japan|china|singapore|australia|"
    r"new zealand|korea|taiwan|hong kong|philippines|uae|emirates|turkey|romania|bulgaria|"
    r"czech|hungary|ukraine|lithuania|estonia|latvia|serbia|croatia|greece|egypt|nigeria|"
    r"kenya|south africa|vietnam|thailand|indonesia|malaysia|europe|asia|africa|emea|apac|"
    r"latam|london|toronto|vancouver|montreal|ottawa|calgary|berlin|munich|paris|madrid|"
    r"barcelona|lisbon|dublin|amsterdam|bangalore|bengaluru|hyderabad|mumbai|pune|delhi|"
    r"gurgaon|tel aviv|sydney|melbourne|tokyo|sao paulo|são paulo|mexico city|warsaw|krakow|"
    r"bucharest|stockholm|copenhagen|zurich|dubai|manchester|edinburgh)\b",
    re.I,
)
_NON_US_CASE_SENSITIVE = re.compile(r"(?<![A-Za-z])(?:UK|EU)(?![A-Za-z])")

_SEGMENT_SPLIT = re.compile(r"\s*(?:;|•|\||\n|/|&|\band\b|\bor\b)\s*", re.I)


def _classify_segment(segment: str) -> LocationVerdict:
    text = segment.strip()
    if not text:
        return LocationVerdict.AMBIGUOUS
    if _CANADIAN_PROVINCE_CA.search(text):
        return LocationVerdict.NON_US
    if _US_WORDS.search(text) or _US_CASE_SENSITIVE.search(text):
        return LocationVerdict.US
    if _NON_US_WORDS.search(text) or _NON_US_CASE_SENSITIVE.search(text):
        return LocationVerdict.NON_US
    return LocationVerdict.AMBIGUOUS  # "Remote", "Hybrid", unfamiliar place names


def classify_location(location: str | None) -> LocationVerdict:
    """US if any listed location is US; non-US only if every one clearly is.

    Postings often list several places ("Remote, Canada; Remote, United States"),
    and one US option is enough. Missing, bare "Remote"/"Hybrid", or unrecognised
    places are ambiguous, never a reason to drop.
    """
    segments = [part for part in _SEGMENT_SPLIT.split(location or "") if part.strip()]
    verdicts = [_classify_segment(segment) for segment in segments]
    if LocationVerdict.US in verdicts:
        return LocationVerdict.US
    if verdicts and all(verdict is LocationVerdict.NON_US for verdict in verdicts):
        return LocationVerdict.NON_US
    return LocationVerdict.AMBIGUOUS


# --------------------------------------------------------------------------- salary

_CURRENCIES = {
    "$": "USD", "US$": "USD", "USD": "USD",
    "CA$": "CAD", "C$": "CAD", "CAD": "CAD",
    "A$": "AUD", "AU$": "AUD", "AUD": "AUD",
    "NZ$": "NZD", "S$": "SGD", "HK$": "HKD",
    "£": "GBP", "GBP": "GBP", "€": "EUR", "EUR": "EUR",
    "CHF": "CHF", "₹": "INR", "INR": "INR",
}  # fmt: skip
_CURRENCY_TOKEN = "|".join(re.escape(token) for token in sorted(_CURRENCIES, key=len, reverse=True))
_AMOUNT = (
    r"(?:(?P<cur__N__>%s)\s?)?"
    r"(?P<num__N__>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?(?P<k__N__>k)?(?![\w])"
    % _CURRENCY_TOKEN
)
_RANGE = re.compile(
    _AMOUNT.replace("__N__", "1")
    + r"\s*(?:-|–|—|to)\s*"
    + _AMOUNT.replace("__N__", "2")
    + r"(?:\s?(?P<tail>%s))?" % _CURRENCY_TOKEN,
    re.I,
)
_NOT_ANNUAL = re.compile(r"^\s*(?:/|per\s|an?\s)\s*(?:hour|hr|month|mo|week|wk|day)\b", re.I)
_SALARY_CONTEXT = re.compile(
    r"salary|compensation|pay|base|range|annual|ote|wage|earn|per year|a year|/yr|yearly",
    re.I,
)
_MIN_ANNUAL, _MAX_ANNUAL = 10_000, 5_000_000


def _amount(number: str, thousands: bool) -> float:
    return float(number.replace(",", "")) * (1000 if thousands else 1)


def _strip_markup(text: str) -> str:
    # Unescape both before and after removing tags: Greenhouse escapes the HTML once
    # and the markup then still holds entities such as "&mdash;" between the figures.
    stripped = re.sub(r"<[^>]+>", " ", html.unescape(text))
    return re.sub(r"\s+", " ", html.unescape(stripped))


def parse_salary_text(text: str | None) -> SalaryRange | None:
    """Find an annual salary range in posting text, or return None.

    Only explicit two-ended ranges with a currency symbol/code count, so single
    figures ("$5,000 stipend"), hourly rates and unrelated numbers are ignored. A
    match also needs pay-related wording just before it. If several ranges appear
    (e.g. per-region tiers), the lowest minimum and highest maximum are returned.
    USD ranges win over other currencies.
    """
    if not text:
        return None
    plain = _strip_markup(text)
    found: dict[str, list[tuple[float, float]]] = {}
    for match in _RANGE.finditer(plain):
        if _NOT_ANNUAL.match(plain[match.end() :]):
            continue
        before = plain[max(0, match.start() - 150) : match.start()]
        after = plain[match.end() : match.end() + 30]
        if not (_SALARY_CONTEXT.search(before) or _SALARY_CONTEXT.search(after)):
            continue
        currency_token = match.group("cur1") or match.group("cur2") or match.group("tail")
        if not currency_token:
            continue
        thousands_high = bool(match.group("k2"))
        low = _amount(match.group("num1"), bool(match.group("k1")))
        high = _amount(match.group("num2"), thousands_high)
        if not match.group("k1") and thousands_high and low < 1000:
            low *= 1000  # "$120 - 150k"
        if not (_MIN_ANNUAL <= low <= high <= _MAX_ANNUAL):
            continue
        found.setdefault(_CURRENCIES[currency_token.upper()], []).append((low, high))
    if not found:
        return None
    currency = "USD" if "USD" in found else next(iter(found))
    ranges = found[currency]
    return SalaryRange(
        minimum=min(low for low, _ in ranges),
        maximum=max(high for _, high in ranges),
        currency=currency,
    )


def salary_below_minimum(
    salary: SalaryRange | None, minimum_salary: int | None, currency: str = "USD"
) -> bool:
    """True only when the stated maximum is clearly below the minimum salary.

    Unknown, partial, malformed or different-currency salaries return False. A range
    that touches or overlaps the minimum (maximum >= minimum) is kept.
    """
    if salary is None or minimum_salary is None:
        return False
    if salary.currency is None or salary.currency.upper() != currency.upper():
        return False
    low, high = salary.minimum, salary.maximum
    if high is None or not math.isfinite(high) or high < 0:
        return False
    if low is not None and (not math.isfinite(low) or low < 0 or low > high):
        return False
    return high < minimum_salary


# --------------------------------------------------------------------------- combined


def evaluate(candidate: JobCandidate, preferences: JobPreferences) -> FilterResult:
    """Apply every filter. Run it without ``salary`` first as a cheap pre-filter.

    Reasons are listed in a fixed order (company, title, location, salary), so
    callers that want a single reason can take the first.
    """
    reasons: list[DropReason] = []
    flags: list[ReviewFlag] = []

    if is_excluded_company(candidate.company, preferences.excluded_companies):
        reasons.append(DropReason.EXCLUDED_COMPANY)
    reasons.extend(title_drop_reasons(candidate.title, preferences.job_titles))

    verdict = classify_location(candidate.location)
    if verdict is LocationVerdict.NON_US:
        reasons.append(DropReason.NON_US_LOCATION)
    elif verdict is LocationVerdict.AMBIGUOUS:
        flags.append(ReviewFlag.LOCATION_UNCONFIRMED)

    if salary_below_minimum(
        candidate.salary, preferences.minimum_salary, preferences.salary_currency
    ):
        reasons.append(DropReason.SALARY_BELOW_MINIMUM)

    # Flags are review hints for jobs that will be saved; dropped jobs have none.
    return FilterResult(reasons=tuple(reasons), flags=() if reasons else tuple(flags))
