"""Tests for read-only application inspection (fake pages; no real browser is ever launched)."""

import json
import re
import threading
from pathlib import Path

import pytest

from fake_playwright import CLOSED_MESSAGE, EMPTY_PAGE, Rig
from src.browser import inspection
from src.browser.inspection import (
    COLLECTOR_JS,
    GREENHOUSE,
    SETTLE_POLLS,
    AtsAdapter,
    InspectionError,
    RawFrame,
    build_inspection,
    inspect_page,
)
from src.browser.manager import BrowserManager
from src.browser.session import (
    BrowserClosedError,
    BrowserLaunchError,
    BrowserNotInstalledError,
    BrowserProfileInUseError,
)

ROOT = Path(__file__).resolve().parents[1]
JOB_URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"
YES_NO = [{"label": "Select...", "value": ""}, {"label": "Yes", "value": "1"}, {"label": "No", "value": "0"}]


def el(**kw) -> dict:
    """What the page script reports for one control (an <input type=text> unless told otherwise)."""
    return {"tag": "input", "type": "text", **kw}


def payload(*elements: dict, scope: str = "selector", url: str = JOB_URL, matched=("#application_form",), **kw) -> dict:
    return {"frame_url": url, "title": "", "scope": scope, "matched_selectors": list(matched), "truncated": False,
            "elements": list(elements), **kw}  # fmt: skip


def build(*elements: dict, **kw):
    scope = kw.pop("scope", "selector")
    matched = kw.pop("matched", ("#application_form",))
    page_url = kw.pop("page_url", JOB_URL)
    frame = RawFrame.model_validate(payload(*elements, scope=scope, matched=matched, url=page_url))
    return build_inspection([frame], requested_url=JOB_URL, page_url=page_url, page_title=kw.pop("title", "Apply"), opened_new_tab=True)


def by_label(result, label: str):
    (found,) = [f for f in result.fields if f.label == label]
    return found


def greenhouse_form() -> list[dict]:
    """What the collector returns for a typical Greenhouse application form."""
    return [
        el(id="first_name", name="first_name", label="First Name *", required=True, aria_required=True),
        el(id="last_name", name="last_name", label="Last Name *", required=True, aria_required=True),
        el(id="email", name="email", type="email", label="Email *", required=True, aria_required=True),
        el(id="phone", name="phone", type="tel", label="Phone"),
        el(id="resume", name="resume", type="file", label="Resume/CV *", accept=".pdf,.doc,.docx", required=True),
        el(id="cover_letter", name="cover_letter", type="file", label="Cover Letter"),
        el(id="question_111", name="question_111", label="LinkedIn Profile"),
        el(id="question_222", tag="textarea", type="", label="Why do you want to work here? *", description="Max 500 words", aria_required=True),
        el(id="question_333", tag="select", type="", label="Are you legally authorized to work in the US? *", options=YES_NO, option_count=3, required=True),
        el(name="question_444", type="radio", id="q444_1", label="Yes", choice_value="1", question="Will you require visa sponsorship? *"),
        el(name="question_444", type="radio", id="q444_2", label="No", choice_value="0", question="Will you require visa sponsorship? *"),
        el(name="question_555[]", type="checkbox", id="q555_1", label="Python", choice_value="p", question="Which languages do you know?"),
        el(name="question_555[]", type="checkbox", id="q555_2", label="Go", choice_value="g", question="Which languages do you know?"),
        el(name="question_555[]", type="checkbox", id="q555_3", label="Rust", choice_value="r", question="Which languages do you know?"),
        el(id="privacy", name="privacy", type="checkbox", label="I agree to the privacy policy *", required=True),
        el(id="gender", tag="select", type="", label="Gender", options=[{"label": "Select...", "value": ""}, {"label": "Female", "value": "1"}], option_count=2),
        el(id="question_666", role="combobox", has_popup="listbox", label="Country *"),
    ]  # fmt: skip


# ================================================================== the result for a Greenhouse form


def test_a_greenhouse_form_is_read_into_structured_fields() -> None:
    result = build(*greenhouse_form())

    assert result.read_only is True and result.ats == "greenhouse" and result.form_found
    assert [(f.label, f.type, f.required) for f in result.fields] == [
        ("First Name", "text", True),
        ("Last Name", "text", True),
        ("Email", "email", True),
        ("Phone", "phone", False),
        ("Resume/CV", "file", True),
        ("Cover Letter", "file", False),
        ("LinkedIn Profile", "text", False),
        ("Why do you want to work here?", "textarea", True),
        ("Are you legally authorized to work in the US?", "select", True),
        ("Will you require visa sponsorship?", "radio", True),
        ("Which languages do you know?", "checkbox", False),
        ("I agree to the privacy policy", "checkbox", True),
        ("Gender", "select", False),
        ("Country", "select", True),
    ]
    assert result.page_title == "Apply" and result.page_url == JOB_URL and result.opened_new_tab is True
    json.dumps(result.model_dump())  # plain structured data, not HTML


def test_standard_custom_and_eeo_questions_are_told_apart() -> None:
    result = build(*greenhouse_form())

    categories = {f.label: f.category for f in result.fields}
    assert categories["First Name"] == categories["Email"] == categories["Resume/CV"] == "standard"
    assert categories["Phone"] == categories["Cover Letter"] == "standard"
    assert categories["LinkedIn Profile"] == categories["Why do you want to work here?"] == "custom"
    assert categories["Will you require visa sponsorship?"] == categories["Which languages do you know?"] == "custom"
    assert categories["Gender"] == "eeo"


def test_bracketed_greenhouse_names_are_understood() -> None:
    result = build(
        el(name="job_application[first_name]", label="First name"),
        el(name="job_application[answers_attributes][0][text_value]", label="Pronouns"),
    )

    assert [f.category for f in result.fields] == ["standard", "custom"]


# ------------------------------------------------------------------ field types


@pytest.mark.parametrize(
    "raw, expected",
    [
        (el(type="text"), "text"),
        (el(type="email"), "email"),
        (el(type="tel"), "phone"),
        (el(type="url"), "url"),
        (el(type="number"), "number"),
        (el(type="date"), "date"),
        (el(type="file"), "file"),
        (el(type="range"), "other"),
        (el(tag="textarea", type=""), "textarea"),
        (el(tag="select", type=""), "select"),
        (el(type="text", role="combobox"), "select"),
    ],
)
def test_each_kind_of_control_gets_its_type(raw: dict, expected: str) -> None:
    assert build({**raw, "label": "Q"}).fields[0].type == expected


def test_text_fields_keep_their_identifiers_and_placeholder() -> None:
    field = build(el(id="question_9", name="job_application[answers][9]", label="City", placeholder="e.g. Boston")).fields[0]

    assert (field.id, field.name, field.placeholder) == ("question_9", "job_application[answers][9]", "e.g. Boston")


def test_a_placeholder_that_repeats_the_label_is_dropped() -> None:
    assert build(el(label="City", placeholder="City")).fields[0].placeholder is None


def test_textareas_carry_their_help_text() -> None:
    field = build(el(tag="textarea", type="", label="Tell us more", description="Up to 500 words")).fields[0]

    assert field.type == "textarea" and field.description == "Up to 500 words"


def test_an_upload_button_labelled_attach_takes_its_name_from_the_question() -> None:
    result = build(
        el(id="resume", type="file", label="Attach", question="Resume/CV *"),
        el(id="cover_letter", type="file", label="Upload file", question="Cover Letter"),
        el(id="portfolio", type="file", label="Portfolio PDF", question="Something else"),
    )

    assert [(f.label, f.required) for f in result.fields] == [
        ("Resume/CV", True),
        ("Cover Letter", False),
        ("Portfolio PDF", False),  # a real label is never replaced
    ]


def test_the_page_script_skips_controls_that_hide_themselves_from_people() -> None:
    """Dropdown widgets add an invisible aria-hidden "required" input beside the real one."""
    assert "getAttribute('aria-hidden') === 'true'" in COLLECTOR_JS


# ------------------------------------------------------------------ dropdowns, radios, checkboxes


def test_dropdown_options_are_listed_without_the_empty_placeholder_choice() -> None:
    field = by_label(build(*greenhouse_form()), "Are you legally authorized to work in the US?")

    assert [(o.label, o.value) for o in field.options] == [("Yes", "1"), ("No", "0")]
    assert not field.options_unavailable and not field.multiple


def test_a_multi_select_is_marked_multiple() -> None:
    field = build(el(tag="select", type="", label="Skills", multiple=True, options=[{"label": "A", "value": "a"}])).fields[0]

    assert field.type == "select" and field.multiple


def test_radio_buttons_with_one_name_are_one_question_with_options() -> None:
    result = build(*greenhouse_form())

    field = by_label(result, "Will you require visa sponsorship?")
    assert [(o.label, o.value) for o in field.options] == [("Yes", "1"), ("No", "0")]
    assert field.name == "question_444" and not field.multiple
    assert len([f for f in result.fields if f.type == "radio"]) == 1  # not one field per button


def test_a_group_is_identified_by_its_name_not_by_its_first_button() -> None:
    result = build(*greenhouse_form())

    for label in ("Will you require visa sponsorship?", "Which languages do you know?"):
        assert by_label(result, label).id is None and by_label(result, label).name


def test_a_group_of_checkboxes_is_one_multiple_choice_question() -> None:
    field = by_label(build(*greenhouse_form()), "Which languages do you know?")

    assert field.type == "checkbox" and field.multiple
    assert [o.label for o in field.options] == ["Python", "Go", "Rust"]


def test_a_single_checkbox_is_labelled_by_its_own_text_and_has_no_options() -> None:
    field = by_label(build(*greenhouse_form()), "I agree to the privacy policy")

    assert field.type == "checkbox" and field.required and field.options == [] and not field.multiple


def test_radio_groups_in_different_forms_stay_separate() -> None:
    one = el(type="radio", name="choice", label="A", choice_value="a", question="Q1", form=0)
    two = el(type="radio", name="choice", label="B", choice_value="b", question="Q2", form=1)

    assert [f.label for f in build(one, two).fields] == ["Q1", "Q2"]


def test_a_dropdown_that_loads_its_choices_when_opened_is_flagged_not_opened() -> None:
    result = build(el(id="q", role="combobox", has_popup="listbox", label="Country *"))

    field = result.fields[0]
    assert field.type == "select" and field.options == [] and field.options_unavailable
    assert any("only load their choices when opened" in note for note in result.notes)


def test_a_very_long_option_list_is_capped_with_a_note() -> None:
    options = [{"label": f"Country {n}", "value": str(n)} for n in range(1, 450)]

    result = build(el(tag="select", type="", label="Country", options=options, option_count=449))

    assert len(result.fields[0].options) == inspection.MAX_OPTIONS
    assert any("only the first 300" in note for note in result.notes)


# ------------------------------------------------------------------ required detection


def test_required_comes_from_the_attribute_aria_or_a_star_in_the_label() -> None:
    result = build(
        el(label="By attribute", required=True),
        el(label="By aria", aria_required=True),
        el(label="By star *"),
        el(label="By word (required)"),
        el(label="Optional"),
    )

    assert [f.required for f in result.fields] == [True, True, True, True, False]
    assert [f.label for f in result.fields] == ["By attribute", "By aria", "By star", "By word", "Optional"]


def test_a_radio_group_is_required_if_any_button_is_or_its_question_has_a_star() -> None:
    by_attribute = [
        el(type="radio", name="a", label="Yes", choice_value="y", question="Q"),
        el(type="radio", name="a", label="No", choice_value="n", question="Q", required=True),
    ]
    by_star = [el(type="radio", name="b", label="Yes", choice_value="y", question="Pick one *")]

    assert build(*by_attribute).fields[0].required and build(*by_star).fields[0].required


def test_a_label_that_merely_mentions_the_word_required_is_not_changed() -> None:
    for text in ("Do you have the required certifications?", "Is a visa required"):
        field = build(el(label=text)).fields[0]

        assert field.label == text and not field.required


# ------------------------------------------------------------------ labels


def test_label_fallbacks_when_the_page_gives_no_label() -> None:
    result = build(
        el(question="Nearby text"),
        el(placeholder="Enter your portfolio URL"),
        el(name="job_application[answers][2][text_value]"),
        el(id="favorite_color"),
        el(),
    )

    assert [f.label for f in result.fields] == [
        "Nearby text",
        "Enter your portfolio URL",
        "text value",
        "favorite color",
        "(unlabelled field)",
    ]


def test_text_from_the_page_is_cleaned_and_bounded() -> None:
    field = build(el(label="Line one\n\n\tline\x00 two " + "x" * 900)).fields[0]

    assert "\n" not in field.label and "\x00" not in field.label and len(field.label) <= 500


# ------------------------------------------------------------------ empty, sign-in and unsupported pages


def test_a_page_without_fields_is_an_empty_result_with_an_explanation() -> None:
    result = build()

    assert result.form_found is False and result.fields == []
    assert any("No application form fields were found" in note for note in result.notes)


def test_a_sign_in_page_is_explained_and_its_password_field_is_not_listed() -> None:
    result = build(el(type="email", label="Email"), el(type="password", label="Password"), scope="form", matched=())

    assert [f.label for f in result.fields] == ["Email"]
    assert any("sign-in page" in note for note in result.notes)


def test_search_boxes_and_other_non_application_controls_are_ignored() -> None:
    result = build(el(type="search", label="Search jobs"), el(label="Name"), scope="form", matched=())

    assert [f.label for f in result.fields] == ["Name"]


def test_a_page_that_is_not_greenhouse_is_read_generically_and_says_so() -> None:
    result = build(el(label="Name"), scope="form", matched=(), page_url="https://careers.example.com/apply")

    assert result.ats == "unknown" and result.form_found
    assert any("not recognised as a Greenhouse form" in note for note in result.notes)


def test_a_page_with_no_form_element_lists_every_visible_field_and_says_so() -> None:
    result = build(el(label="Name"), scope="document", matched=(), page_url="https://x.example/apply")

    assert any("No <form> element was found" in note for note in result.notes)


@pytest.mark.parametrize(
    "page_url, frame_url, matched",
    [
        ("https://boards.greenhouse.io/x/jobs/1", "https://boards.greenhouse.io/x/jobs/1", []),
        ("https://job-boards.greenhouse.io/x/jobs/1", "", []),
        ("https://careers.example.com/job", "https://careers.example.com/job", ["#application_form"]),
        ("https://careers.example.com/job", "https://job-boards.greenhouse.io/embed/job_app?for=x", []),
    ],
)
def test_greenhouse_is_recognised_by_address_selector_or_embedded_frame(page_url: str, frame_url: str, matched: list) -> None:
    frame = RawFrame.model_validate(payload(el(label="Name"), url=frame_url, matched=matched))

    result = build_inspection([frame], requested_url=page_url, page_url=page_url, page_title=None, opened_new_tab=False)

    assert result.ats == "greenhouse" and result.page_title is None


def test_values_typed_into_the_form_are_never_part_of_the_result() -> None:
    typed = el(id="email", type="email", label="Email", value="private.person@example.com", selected_value="x", text="secret")
    select = el(tag="select", type="", label="Pick", value="chosen", options=[{"label": "A", "value": "a", "selected": True}])

    result = build(typed, select)

    dumped = json.dumps(result.model_dump())
    assert "private.person" not in dumped and "chosen" not in dumped and "secret" not in dumped
    assert not {"value", "selected", "checked", "text"} & set(result.fields[0].model_dump())


def test_a_new_ats_is_one_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    lever = AtsAdapter(name="greenhouse", hosts=("jobs.example-ats.com",), form_selectors=("#apply",), standard_keys=frozenset({"full_name"}))
    monkeypatch.setattr(inspection, "ADAPTERS", (GREENHOUSE, lever))
    frame = RawFrame.model_validate(payload(el(id="full_name", label="Full name"), url="https://jobs.example-ats.com/x", matched=["#apply"]))

    result = build_inspection([frame], requested_url="u", page_url="https://jobs.example-ats.com/x", page_title=None, opened_new_tab=True)

    assert result.fields[0].category == "standard"
    assert "#apply" in inspection._all_scope_selectors()


# ================================================================== reading a live (fake) page


@pytest.fixture
def profile(tmp_path: Path) -> Path:
    return tmp_path / "work" / "browser-profile"


@pytest.fixture
def managers():
    created: list[BrowserManager] = []

    def make(rig: Rig, **kwargs: object) -> BrowserManager:
        kwargs.setdefault("idle_check_seconds", 30)
        manager = BrowserManager(lambda: rig.settings, starter=rig.starter, **kwargs)  # type: ignore[arg-type]
        created.append(manager)
        return manager

    yield make
    for manager in created:
        manager.close()


def site(rig: Rig, url: str = JOB_URL, *elements: dict, title: str = "Apply for Engineer", **kw) -> None:
    rig.playwright.context.sites[url] = {"title": title, "main": payload(*elements, url=url), **kw}


def test_inspecting_opens_the_page_when_it_is_not_open_and_reads_the_form(profile: Path, managers) -> None:
    rig = Rig(profile)
    site(rig, JOB_URL, *greenhouse_form())

    result = managers(rig).inspect_url(JOB_URL)

    assert result.opened_new_tab is True and result.form_found and result.ats == "greenhouse"
    assert result.page_title == "Apply for Engineer" and len(result.fields) == 14
    (page,) = rig.playwright.context.pages
    assert page.visited == [JOB_URL] and page.goto_kwargs == [{"wait_until": "commit", "timeout": 15_000}]


def test_inspecting_reuses_the_tab_that_open_application_opened(profile: Path, managers) -> None:
    rig = Rig(profile)
    site(rig, JOB_URL, el(label="Name"))
    manager = managers(rig)
    manager.open_url(JOB_URL)

    result = manager.inspect_url(JOB_URL)

    assert result.opened_new_tab is False and len(rig.playwright.context.pages) == 1
    assert rig.playwright.context.pages[0].visited == [JOB_URL]  # not navigated or reloaded again


def test_inspecting_twice_does_not_open_more_tabs_or_bring_the_window_forward_again(profile: Path, managers) -> None:
    rig = Rig(profile)
    site(rig, JOB_URL, el(label="Name"))
    manager = managers(rig)

    manager.inspect_url(JOB_URL)
    second = manager.inspect_url(JOB_URL)

    page = rig.playwright.context.pages[0]
    assert second.opened_new_tab is False and len(rig.playwright.context.pages) == 1
    assert page.visited == [JOB_URL] and page.brought_to_front == 1


def test_a_tab_the_user_closed_is_opened_again(profile: Path, managers) -> None:
    rig = Rig(profile)
    site(rig, JOB_URL, el(label="Name"))
    manager = managers(rig)
    manager.open_url(JOB_URL)
    rig.playwright.context.pages[0].close_tab()

    result = manager.inspect_url(JOB_URL)

    assert result.opened_new_tab is True and len(rig.playwright.context.pages) == 2


def test_tabs_the_user_opened_themselves_are_never_inspected(profile: Path, managers) -> None:
    rig = Rig(profile)
    site(rig, JOB_URL, el(label="Name"))
    manager = managers(rig)
    manager.open_url(JOB_URL)
    context = rig.playwright.context
    # The user opens their own tabs, one of them on the very same address.
    mail, bank, same = context.new_page(), context.new_page(), context.new_page()
    mail.url, bank.url, same.url = "https://mail.example.com/inbox", "https://bank.example.com/", JOB_URL
    for stranger in (mail, bank, same):
        stranger.main_frame.responses = [payload(el(label="PRIVATE", value="secret"), url=stranger.url)]

    result = manager.inspect_url(JOB_URL)

    assert [f.label for f in result.fields] == ["Name"]
    assert all(stranger.main_frame.evaluations == [] for stranger in (mail, bank, same))
    assert context.pages[0].main_frame.evaluations  # only the tab we opened was read


def test_a_tab_the_user_opened_on_the_same_address_is_not_read_either(profile: Path, managers) -> None:
    """Even the application page itself, opened by hand, is theirs: we open and read our own tab."""
    rig = Rig(profile)
    site(rig, JOB_URL, el(label="Ours"))
    manager = managers(rig)
    manager.open_url("https://example.com/something-else")  # starts the browser; our blank tab is now used
    context = rig.playwright.context
    theirs = context.new_page()
    theirs.url = JOB_URL
    theirs.main_frame.responses = [payload(el(label="THEIRS", value="typed secret"), url=JOB_URL)]

    result = manager.inspect_url(JOB_URL)

    assert [f.label for f in result.fields] == ["Ours"] and result.opened_new_tab is True
    assert theirs.main_frame.evaluations == []


def test_inspecting_one_job_never_reads_the_tab_of_another(profile: Path, managers) -> None:
    other = "https://boards.greenhouse.io/other/jobs/2"
    rig = Rig(profile)
    site(rig, JOB_URL, el(label="Mine"))
    site(rig, other, el(label="Theirs"))
    manager = managers(rig)
    manager.open_url(other)
    manager.open_url(JOB_URL)

    result = manager.inspect_url(JOB_URL)

    first, second = rig.playwright.context.pages
    assert [f.label for f in result.fields] == ["Mine"]
    assert first.main_frame.evaluations == [] and second.main_frame.evaluations


def test_an_embedded_greenhouse_form_is_read_and_other_frames_are_not(profile: Path, managers) -> None:
    careers = "https://careers.example.com/jobs/1?gh_jid=1"
    embed = "https://job-boards.greenhouse.io/embed/job_app?for=example&token=1"
    rig = Rig(profile)
    rig.playwright.context.sites[careers] = {
        "title": "Careers",
        "main": payload(url=careers, scope="form", matched=()),  # the company page itself has no form
        "frames": [
            (embed, payload(el(id="first_name", label="First Name *", required=True), url=embed)),
            ("https://www.google.com/recaptcha/api2/anchor", payload(el(label="NOT AN APPLICATION FIELD"), url="recaptcha")),
            ("https://chat.vendor.example/widget", payload(el(label="Chat box"), url="chat")),
        ],
    }

    result = managers(rig).inspect_url(careers)

    assert result.ats == "greenhouse" and [f.label for f in result.fields] == ["First Name"]
    page = rig.playwright.context.pages[0]
    assert [bool(f.evaluations) for f in page.frames] == [True, True, False, False]  # third-party frames untouched


def test_a_form_that_renders_late_is_found(profile: Path, managers) -> None:
    rig = Rig(profile)
    form = payload(el(label="Name"), el(label="Email", type="email"))
    rig.playwright.context.sites[JOB_URL] = {"title": "t", "main": [payload(), payload(), form]}

    result = managers(rig).inspect_url(JOB_URL)

    assert [f.label for f in result.fields] == ["Name", "Email"]
    assert rig.playwright.context.pages[0].waits  # it waited for the page to render


def test_a_page_that_never_shows_a_form_is_an_empty_result_after_a_bounded_wait(profile: Path, managers) -> None:
    rig = Rig(profile)
    site(rig, JOB_URL)

    result = managers(rig).inspect_url(JOB_URL)

    assert result.form_found is False and result.fields == []
    assert len(rig.playwright.context.pages[0].waits) == SETTLE_POLLS


def test_a_page_that_is_slow_to_finish_loading_is_still_read(profile: Path, managers) -> None:
    rig = Rig(profile)
    site(rig, JOB_URL, el(label="Name"))
    manager = managers(rig)
    manager.open_url(JOB_URL)
    rig.playwright.context.pages[0].load_state_error = RuntimeError("Timeout 15000ms exceeded.")

    assert [f.label for f in manager.inspect_url(JOB_URL).fields] == ["Name"]


# ------------------------------------------------------------------ pages that cannot be inspected


def test_a_page_that_failed_to_load_is_reported_as_an_error(profile: Path, managers) -> None:
    rig = Rig(profile, goto_error=RuntimeError("net::ERR_NAME_NOT_RESOLVED at https://nope.invalid\n Call log: x"))

    with pytest.raises(InspectionError, match="ERR_NAME_NOT_RESOLVED") as excinfo:
        managers(rig).inspect_url("https://nope.invalid/job")

    assert "Call log" not in str(excinfo.value)


@pytest.mark.parametrize(
    "shown, message",
    [
        ("chrome-error://chromewebdata/", "did not load"),
        ("chrome://settings", "can't be inspected"),
        ("file:///C:/x.html", "can't be inspected"),
        ("devtools://x", "can't be inspected"),
    ],
)
def test_a_tab_showing_an_error_or_browser_page_is_not_inspected(profile: Path, managers, shown: str, message: str) -> None:
    rig = Rig(profile)
    manager = managers(rig)
    manager.open_url(JOB_URL)
    rig.playwright.context.pages[0].url = shown

    with pytest.raises(InspectionError, match=message):
        manager.inspect_url(JOB_URL)

    assert rig.playwright.context.pages[0].main_frame.evaluations == []


def test_an_unreadable_page_script_result_is_an_error(profile: Path, managers) -> None:
    rig = Rig(profile)
    rig.playwright.context.sites[JOB_URL] = {"title": "t", "main": {"elements": "not a list"}}

    with pytest.raises(InspectionError, match="could not be read"):
        managers(rig).inspect_url(JOB_URL)


def test_a_script_failure_is_a_short_error(profile: Path, managers) -> None:
    rig = Rig(profile)
    manager = managers(rig)
    manager.open_url(JOB_URL)
    rig.playwright.context.pages[0].main_frame.evaluate_error = RuntimeError("Execution context was destroyed\n  at long.stack")

    with pytest.raises(InspectionError, match="Execution context was destroyed") as excinfo:
        manager.inspect_url(JOB_URL)

    assert "long.stack" not in str(excinfo.value)


# ------------------------------------------------------------------ the browser itself


def test_after_the_user_closes_the_window_inspection_starts_a_fresh_browser(profile: Path, managers) -> None:
    rig = Rig(profile, fresh_each_start=True)
    site(rig, JOB_URL, el(label="Name"))
    manager = managers(rig)
    manager.inspect_url(JOB_URL)
    rig.playwright.context.simulate_user_closing_the_window()
    rig.playwright.context.sites = {}
    # the next browser serves the same site
    original_starter = rig.starter

    def starter():
        playwright = original_starter()
        playwright.context.sites[JOB_URL] = {"title": "t", "main": payload(el(label="Name"))}
        return playwright

    manager._starter = starter  # type: ignore[attr-defined]

    result = manager.inspect_url(JOB_URL)

    assert result.opened_new_tab is True and rig.starts == 2 and result.fields[0].label == "Name"


def test_a_browser_that_keeps_closing_is_reported(profile: Path, managers) -> None:
    rig = Rig(profile, fresh_each_start=True, goto_error=RuntimeError(CLOSED_MESSAGE))

    with pytest.raises(BrowserLaunchError, match="closed again"):
        managers(rig).inspect_url(JOB_URL)


def test_a_missing_chromium_and_a_busy_profile_are_reported_like_open_application(profile: Path, managers) -> None:
    rig = Rig(profile)
    rig.playwright.launch_error = RuntimeError("Executable doesn't exist at C:\\x\\chrome.exe")
    with pytest.raises(BrowserNotInstalledError):
        managers(rig).inspect_url(JOB_URL)

    from src.browser.session import ProfileLock, lock_path

    other = ProfileLock(lock_path(profile))
    other.acquire()
    try:
        with pytest.raises(BrowserProfileInUseError):
            managers(Rig(profile)).inspect_url(JOB_URL)
    finally:
        other.release()


def test_inspection_runs_on_the_browser_thread_not_the_callers(profile: Path, managers) -> None:
    rig = Rig(profile)
    site(rig, JOB_URL, el(label="Name"))

    managers(rig).inspect_url(JOB_URL)

    assert len(rig.events.threads) == 1 and threading.get_ident() not in rig.events.threads


# ================================================================== read-only guarantees


def test_inspection_never_fills_uploads_clicks_or_submits(profile: Path, managers) -> None:
    rig = Rig(profile)
    site(rig, JOB_URL, *greenhouse_form())
    manager = managers(rig)

    manager.inspect_url(JOB_URL)
    manager.inspect_url(JOB_URL)

    context = rig.playwright.context
    assert context.forbidden == []  # no fill/click/check/press/set_input_files/submit was even attempted
    assert [name for name in rig.events if name not in ("start", "launch", "new_page") and not name.startswith("goto")] == []
    assert context.pages[0].visited == [JOB_URL]  # one navigation, to open it; never reloaded or navigated


def test_the_only_script_ever_run_in_a_page_is_the_collector(profile: Path, managers) -> None:
    rig = Rig(profile)
    site(rig, JOB_URL, el(label="Name"))
    managers(rig).inspect_url(JOB_URL)

    scripts = {script for frame in rig.playwright.context.pages[0].frames for script, _ in frame.evaluations}

    assert scripts == {COLLECTOR_JS}


def test_a_fake_page_really_does_refuse_mutations() -> None:
    """Guards the guard: the fake records and refuses anything that could change a page."""
    rig = Rig(Path("unused"))
    page = rig.playwright.context.pages[0]

    for action in ("fill", "click", "set_input_files", "press", "check", "select_option", "type"):
        with pytest.raises(AssertionError):
            getattr(page, action)("#x")

    assert rig.playwright.context.forbidden == ["fill", "click", "set_input_files", "press", "check", "select_option", "type"]


def test_the_page_script_cannot_change_a_page() -> None:
    forbidden_calls = [
        r"\.click\(", r"\.focus\(", r"\.blur\(", r"dispatchEvent", r"\.submit\(", r"requestSubmit", r"\.select\(", r"\.reset\(",
        r"setAttribute", r"removeAttribute", r"appendChild", r"insertBefore", r"\.remove\(", r"scrollIntoView", r"\.scroll\w*\(",
        r"fetch\(", r"XMLHttpRequest", r"window\.open", r"\.write\(", r"execCommand", r"localStorage", r"sessionStorage", r"document\.cookie",
        r"\.setSelectionRange", r"\.stepUp", r"\.stepDown", r"\.showPicker", r"\.dispatch",
    ]  # fmt: skip
    for pattern in forbidden_calls:
        assert not re.search(pattern, COLLECTOR_JS), pattern
    # No assignment to anything in the page, and the value a person typed is never read.
    assert not re.search(r"\.(value|checked|selected|innerHTML|outerHTML|textContent|href|src|disabled|required)\s*=[^=]", COLLECTOR_JS)
    assert not re.search(r"\blocation\s*=[^=]", COLLECTOR_JS)
    assert ".value" not in COLLECTOR_JS and ".checked" not in COLLECTOR_JS and ".selected" not in COLLECTOR_JS


def test_the_python_side_only_reads() -> None:
    source = (ROOT / "src" / "browser" / "inspection.py").read_text(encoding="utf-8")

    for forbidden in (".fill(", ".click(", ".type(", ".press(", ".check(", ".select_option(", "set_input_files", ".hover(",
                      ".dispatch_event(", ".focus(", ".set_checked(", ".tap(", ".drag_to(", ".keyboard", ".mouse",
                      ".goto(", ".reload(", ".go_back(", ".go_forward(", ".submit", ".add_init_script", ".route("):  # fmt: skip
        assert forbidden not in source, forbidden
    evaluations = re.findall(r"\.evaluate\(([^,)]*)", source)
    assert evaluations and all(argument.strip() == "COLLECTOR_JS" for argument in evaluations)
