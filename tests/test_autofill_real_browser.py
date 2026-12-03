"""Dropdown and radio autofill against a REAL headless Chromium, on local test pages only.

The fake Playwright in the other tests proves the logic; this proves the page scripts and the
Playwright calls behave the way the fake assumes. Everything here is local and temporary:

* the browser is headless and uses a throwaway profile folder (never ``data/browser-profile``);
* the pages are served by a tiny HTTP server on 127.0.0.1 that exists only for this module;
* nothing is submitted anywhere: each page's form would only set a flag if it were submitted.

The module is skipped (not failed) when Playwright or its Chromium is not installed.
"""

from __future__ import annotations

import http.server
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.application_answers import field_key
from src.browser.autofill import AutofillRefusedError, AutofillTarget, autofill_page
from src.browser.inspection import ApplicationInspection, inspect_page
from src.browser.session import BrowserClosedError, BrowserError, BrowserSession, BrowserSettings

# Every page records what happened to it, so a test can prove nothing but the intended choices was done.
TRACKER = """
<script>
  window.__events = [];
  window.__submitted = false;
  for (const type of ['click', 'change', 'input', 'submit', 'keydown']) {
    document.addEventListener(type, (e) => {
      const t = e.target;
      window.__events.push(type + ':' + (t.id || t.name || t.tagName));
      if (type === 'submit') { window.__submitted = true; e.preventDefault(); }
    }, true);
  }
</script>
"""

COMMON = """
<label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text" required>
<label for="resume">Resume</label><input id="resume" name="resume" type="file">
<label><input type="checkbox" id="terms" name="terms"> I agree to the terms</label>
<button type="submit" id="submit_button">Submit Application</button>
"""


# A tiny stand-in for the custom dropdowns real sites use (the page's own script, not the code under test): a combobox button,
# a searchable input whose options load late, a visible listbox, and two controls autofill must leave alone.
WIDGETS = """
<script>
  const closeAll = () => {};
  function openList(box, list) { list.hidden = false; box.setAttribute('aria-expanded', 'true'); }
  function closeList(box, list) { list.hidden = true; box.setAttribute('aria-expanded', 'false'); }
  function choose(list, option, done) {
    if (option.getAttribute('aria-disabled') === 'true') return;
    for (const o of list.querySelectorAll('[role=option]')) o.setAttribute('aria-selected', String(o === option));
    done(option.textContent);
  }
  // a combobox button with a popup listbox
  for (const id of ['cb_country', 'cb_noid', 'cb_consent']) {
    const box = document.getElementById(id), list = document.getElementById(id + '_list');
    box.addEventListener('click', () => (list.hidden ? openList(box, list) : closeList(box, list)));
    list.addEventListener('click', (e) => {
      const option = e.target.closest('[role=option]');
      if (option) choose(list, option, (text) => { box.textContent = text; window['__' + id] = text; closeList(box, list); });
    });
  }
  // a searchable input whose options arrive 150 ms after it opens or is typed into
  const schools = ['State University', 'City College', 'Tech Institute', 'Harbor University', 'North College', 'Lakeside Academy'];
  const input = document.getElementById('cb_school'), sList = document.getElementById('cb_school_list');
  let picked = null;
  const render = () => {
    setTimeout(() => {
      const typed = input.value.trim().toLowerCase();
      const shown = typed ? schools.filter((n) => n.toLowerCase().includes(typed)) : picked ? schools : schools.slice(0, 2);
      sList.innerHTML = '';
      shown.forEach((name, i) => {
        const li = document.createElement('li');
        li.id = 'sc_' + schools.indexOf(name); li.setAttribute('role', 'option');
        li.setAttribute('aria-selected', String(name === picked)); li.textContent = name; sList.appendChild(li);
      });
    }, 150);
  };
  input.addEventListener('click', () => { if (sList.hidden) { openList(input, sList); render(); } else closeList(input, sList); });
  input.addEventListener('input', () => { openList(input, sList); render(); });
  sList.addEventListener('click', (e) => {
    const option = e.target.closest('[role=option]');
    if (option) choose(sList, option, (text) => { picked = text; window.__school = text; input.value = ''; closeList(input, sList); });
  });
  // an arbitrary clickable element that merely looks like a dropdown
  document.getElementById('fake_dd').addEventListener('click', () => { window.__fake_clicked = true; });
  // a visible listbox
  const level = document.getElementById('level');
  level.addEventListener('click', (e) => {
    const option = e.target.closest('[role=option]');
    if (option) choose(level, option, (text) => { window.__level = text; });
  });
</script>
"""

PAGES: dict[str, str] = {
    "/dropdowns": f"""<html><head><title>Dropdowns</title>{TRACKER}</head><body>
<form id="application_form" action="/never-submitted">{COMMON}
<label for="country">Country</label>
<select id="country" name="country">
  <option value="">Select...</option><option value="US">United States</option>
  <option value="GB">United Kingdom</option><option value="CA">Canada</option>
</select>
<label for="source">How did you hear about us?</label>
<select id="source" name="source">
  <option value="">Please select</option><option value="ref">Referral</option><option value="web">Website</option>
</select>
<label for="visa">Need sponsorship?</label>
<select id="visa" name="visa"><option value="">Select</option><option value="y">Yes</option><option value="n">No</option></select>
<label for="pre">Preselected</label>
<select id="pre" name="pre"><option value="">Select...</option><option value="a" selected>Alpha</option><option value="b">Beta</option></select>
<label for="levels">Level</label>
<select id="levels" name="levels">
  <option value="">Select...</option><option value="j">Junior</option><option value="s" disabled>Senior</option>
  <optgroup label="Closed" disabled><option value="x">Closed group</option></optgroup>
  <option value="p">Principal</option><option value="P">PRINCIPAL</option>
</select>
<label for="work">Work type</label>
<select id="work" name="work"><option value="">Select...</option><option value="ft">Full-time</option><option>Part-time</option></select>
</form></body></html>""",
    "/radios": f"""<html><head><title>Radios</title>{TRACKER}</head><body>
<form id="application_form" action="/never-submitted">{COMMON}
<fieldset><legend>Willing to relocate?</legend>
  <label for="rel_yes"><input type="radio" id="rel_yes" name="relocate" value="yes"> Yes</label>
  <label for="rel_no"><input type="radio" id="rel_no" name="relocate" value="no"> No</label></fieldset>
<fieldset><legend>Prefer remote work?</legend>
  <label><input type="radio" name="remote" value="1"> Yes, remote</label>
  <label><input type="radio" name="remote" value="2" checked> Hybrid</label>
  <label><input type="radio" name="remote" value="3"> On-site</label></fieldset>
<fieldset><legend>Case check</legend>
  <label><input type="radio" id="case_a" name="case" value="a"> Maybe</label>
  <label><input type="radio" id="case_b" name="case" value="b"> No</label></fieldset>
<fieldset><legend>Twins</legend>
  <label><input type="radio" id="tw_1" name="twins" value="1"> Same</label>
  <label><input type="radio" id="tw_2" name="twins" value="2"> Same</label></fieldset>
<fieldset><legend>Styled</legend>
  <label class="pill"><input type="radio" id="st_a" name="styled" value="a" style="display:none"> Morning</label>
  <label class="pill"><input type="radio" id="st_b" name="styled" value="b" style="display:none"> Evening</label></fieldset>
<fieldset><legend>Disabled choices</legend>
  <label><input type="radio" id="dis_a" name="dis" value="a" disabled> Available</label>
  <label><input type="radio" id="dis_b" name="dis" value="b"> Other</label></fieldset>
<fieldset><legend>I acknowledge and consent to the privacy policy</legend>
  <label><input type="radio" id="ack_y" name="ack" value="y"> Yes</label>
  <label><input type="radio" id="ack_n" name="ack" value="n"> No</label></fieldset>
<fieldset><legend>Gender</legend>
  <label><input type="radio" id="g_f" name="gender" value="f"> Female</label>
  <label><input type="radio" id="g_m" name="gender" value="m"> Male</label></fieldset>
<div><p>Sponsor?</p>
  <input type="radio" id="sp_y" name="sponsor" value="y" aria-label="Yes"><input type="radio" id="sp_n" name="sponsor" value="n" aria-label="No"></div>
</form></body></html>""",
    "/checkboxes": f"""<html><head><title>Checkboxes</title>{TRACKER}</head><body>
<form id="application_form" action="/never-submitted">{COMMON}
<fieldset><legend>Skills</legend>
  <label><input type="checkbox" id="sk_py" name="skills" value="py"> Python</label>
  <label><input type="checkbox" id="sk_go" name="skills" value="go"> Go</label>
  <label><input type="checkbox" id="sk_rs" name="skills" value="rs"> Rust</label></fieldset>
<label><input type="checkbox" id="relocate" name="relocate" value="1"> Open to relocation</label>
<fieldset><legend>Tools</legend>
  <label><input type="checkbox" id="tl_git" name="tools" value="git" checked> Git</label>
  <label><input type="checkbox" id="tl_dk" name="tools" value="dk"> Docker</label></fieldset>
<fieldset><legend>Styled</legend>
  <label class="pill"><input type="checkbox" id="st_a" name="styled" value="a" style="display:none"> Morning</label>
  <label class="pill"><input type="checkbox" id="st_b" name="styled" value="b" style="display:none"> Evening</label></fieldset>
<fieldset><legend>Disabled choices</legend>
  <label><input type="checkbox" id="dis_a" name="dis" value="a" disabled> Available</label>
  <label><input type="checkbox" id="dis_b" name="dis" value="b"> Other</label></fieldset>
<label><input type="checkbox" id="cert" name="cert"> I certify that everything above is true</label>
<fieldset><legend>Select all that apply</legend>
  <label><input type="checkbox" id="ap_h" name="apply" value="h"> Hispanic or Latino</label>
  <label><input type="checkbox" id="ap_p" name="apply" value="p"> Python 3</label></fieldset>
<label><input type="checkbox" id="revert" name="revert" value="1" onchange="this.checked = false"> Stubborn box</label>
</form></body></html>""",
    "/custom": f"""<html><head><title>Custom</title>{TRACKER}</head><body>
<form id="application_form" action="/never-submitted">{COMMON}
<label for="cb_country" id="cb_country_label">Country</label>
<button type="button" id="cb_country" role="combobox" aria-haspopup="listbox" aria-expanded="false" aria-controls="cb_country_list" aria-labelledby="cb_country_label">Select…</button>
<ul id="cb_country_list" role="listbox" hidden>
  <li role="option" id="co_us" aria-selected="false">United States</li>
  <li role="option" id="co_ca" aria-selected="false">Canada</li>
  <li role="option" id="co_gb" aria-selected="false">United Kingdom</li>
  <li role="option" id="co_xx" aria-selected="false" aria-disabled="true">Atlantis</li></ul>
<label for="cb_school">School</label>
<input type="text" id="cb_school" role="combobox" aria-autocomplete="list" aria-haspopup="listbox" aria-expanded="false" aria-controls="cb_school_list">
<ul id="cb_school_list" role="listbox" hidden></ul>
<div id="level" role="listbox" aria-label="Level">
  <div role="option" id="lv_j" aria-selected="false">Junior</div><div role="option" id="lv_m" aria-selected="false">Mid</div>
  <div role="option" id="lv_s" aria-selected="false">Senior</div></div>
<button type="button" id="cb_consent" role="combobox" aria-haspopup="listbox" aria-expanded="false" aria-controls="cb_consent_list" aria-label="I agree to the terms">Choose…</button>
<ul id="cb_consent_list" role="listbox" hidden><li role="option" id="cn_y" aria-selected="false">Yes</li><li role="option" id="cn_n" aria-selected="false">No</li></ul>
<button type="button" id="cb_noid" role="combobox" aria-haspopup="listbox" aria-expanded="false" aria-controls="cb_noid_list" aria-label="Team">Pick…</button>
<ul id="cb_noid_list" role="listbox" hidden><li role="option" aria-selected="false">Platform</li><li role="option" aria-selected="false">Growth</li></ul>
<div id="fake_dd" aria-haspopup="listbox" aria-label="Looks like a dropdown" tabindex="0">Choose…</div>
</form>{WIDGETS}</body></html>""",
}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - the name http.server looks for
        path = self.path.split("?")[0]
        body = PAGES.get(path)
        if body is None:
            self.send_response(200 if path == "/elsewhere" else 404)
            body = "<html><body>elsewhere</body></html>" if path == "/elsewhere" else ""
        else:
            self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture(scope="module")
def browser(tmp_path_factory: pytest.TempPathFactory) -> Iterator[BrowserSession]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip("Playwright is not installed")
    profile = tmp_path_factory.mktemp("real-browser") / "profile"
    # The suite blocks the default starter on purpose; this module starts its own, headless, on a temp profile.
    session = BrowserSession(BrowserSettings(profile_dir=profile, headless=True), starter=lambda: sync_playwright().start())
    try:
        session.start()
    except BrowserError as exc:
        pytest.skip(f"Chromium could not be started: {exc}")
    try:
        yield session
    finally:
        session.close()


class Tab:
    """One inspected test page in the real browser."""

    def __init__(self, session: BrowserSession, url: str) -> None:
        self.url = url
        self.page = session.open_tab(url)
        self.inspection: ApplicationInspection = inspect_page(self.page, requested_url=url, opened_new_tab=True)
        taken: set[str] = set()
        self.keyed = [(field_key(f, taken), f) for f in self.inspection.fields]
        self.expected = {key for key, _ in self.keyed}

    def target(self, label: str, answer: str, **kw: object) -> AutofillTarget:
        key, field = next((k, f) for k, f in self.keyed if f.label == label)
        return AutofillTarget(answer_id=1, field_key=key, field=field, text=answer, **kw)  # type: ignore[arg-type]

    def run(self, *targets: AutofillTarget, inspected: str | None = None):
        return autofill_page(
            self.page,
            requested_url=self.url,
            inspected_page_url=inspected or self.inspection.page_url,
            targets=list(targets),
            expected_keys=self.expected,
        )

    def js(self, script: str) -> object:
        return self.page.evaluate(script)

    def value(self, selector: str) -> str:
        return self.page.evaluate("(s) => document.querySelector(s).value", selector)

    def checked(self, name: str) -> str | None:
        return self.page.evaluate("(n) => { const c = document.querySelector(`input[name=${n}]:checked`); return c ? c.value : null }", name)

    def events(self) -> list[str]:
        return self.page.evaluate("window.__events")

    def close(self) -> None:
        self.page.close()


@pytest.fixture
def dropdowns(browser: BrowserSession, server: str) -> Iterator[Tab]:
    tab = Tab(browser, server + "/dropdowns")
    yield tab
    tab.close()


@pytest.fixture
def radios(browser: BrowserSession, server: str) -> Iterator[Tab]:
    tab = Tab(browser, server + "/radios")
    yield tab
    tab.close()


@pytest.fixture
def checkboxes(browser: BrowserSession, server: str) -> Iterator[Tab]:
    tab = Tab(browser, server + "/checkboxes")
    yield tab
    tab.close()


@pytest.fixture
def custom(browser: BrowserSession, server: str) -> Iterator[Tab]:
    tab = Tab(browser, server + "/custom")
    yield tab
    tab.close()


def ticked(tab: Tab) -> set[str]:
    return set(tab.page.evaluate("Array.from(document.querySelectorAll('input[type=checkbox]:checked')).map((c) => c.id)"))


def codes(result) -> dict[str, tuple[str, str | None]]:
    return {f.label: (f.status, f.code) for f in result.fields}


# ----------------------------------------------------------------------------- what inspection reports


def test_inspection_lists_the_dropdowns_and_radio_groups_these_tests_use(dropdowns: Tab, radios: Tab) -> None:
    country = next(f for _, f in dropdowns.keyed if f.label == "Country")
    assert (country.type, [(o.label, o.value) for o in country.options]) == (
        "select", [("United States", "US"), ("United Kingdom", "GB"), ("Canada", "CA")]
    )  # the empty-value placeholder is not listed
    relocate = next(f for _, f in radios.keyed if f.label == "Willing to relocate?")
    assert (relocate.type, relocate.name, [(o.label, o.value) for o in relocate.options]) == (
        "radio", "relocate", [("Yes", "yes"), ("No", "no")]
    )


# ----------------------------------------------------------------------------- dropdowns


def test_dropdowns_are_filled_by_value_label_and_unique_case_insensitive_match(dropdowns: Tab) -> None:
    result = dropdowns.run(
        dropdowns.target("Country", "GB"),  # exact value
        dropdowns.target("How did you hear about us?", "Website"),  # exact label
        dropdowns.target("Need sponsorship?", "yes"),  # unique case-insensitive label
        dropdowns.target("Work type", "Part-time"),  # an option with no value attribute
    )

    assert codes(result) == {
        "Country": ("filled", None),
        "How did you hear about us?": ("filled", None),
        "Need sponsorship?": ("filled", None),
        "Work type": ("filled", None),
    }
    assert [dropdowns.value(f"#{i}") for i in ("country", "source", "visa", "work")] == ["GB", "web", "y", "Part-time"]
    assert "change:country" in dropdowns.events()  # the page saw a real change event
    assert result.submitted is False


def test_dropdown_answers_that_do_not_match_exactly_leave_the_dropdown_alone(dropdowns: Tab) -> None:
    result = dropdowns.run(
        dropdowns.target("Country", "USA"),  # not "equivalent wording"
        dropdowns.target("How did you hear about us?", "Referal"),
        dropdowns.target("Level", "Senior"),  # a disabled option
    )

    assert codes(result) == {
        "Country": ("skipped", "no_matching_option"),
        "How did you hear about us?": ("skipped", "no_matching_option"),
        "Level": ("skipped", "no_matching_option"),
    }
    assert [dropdowns.value(f"#{i}") for i in ("country", "source", "levels")] == ["", "", ""]
    assert not [e for e in dropdowns.events() if e.startswith("change")]


def test_options_in_a_disabled_group_and_case_only_twins_are_handled(dropdowns: Tab) -> None:
    result = dropdowns.run(dropdowns.target("Level", "Closed group"))
    assert codes(result) == {"Level": ("skipped", "no_matching_option")}  # inside a disabled <optgroup>
    assert dropdowns.value("#levels") == ""

    twins = dropdowns.run(dropdowns.target("Level", "principal"))  # "Principal" and "PRINCIPAL" differ from it only in case
    assert codes(twins) == {"Level": ("skipped", "ambiguous_option")}
    exact = dropdowns.run(dropdowns.target("Level", "PRINCIPAL"))  # an exact match is preferred
    assert codes(exact) == {"Level": ("filled", None)} and dropdowns.value("#levels") == "P"


def test_an_existing_dropdown_selection_is_kept_until_the_user_confirms(dropdowns: Tab) -> None:
    kept = dropdowns.run(dropdowns.target("Preselected", "Beta"))

    assert (kept.fields[0].code, kept.fields[0].can_replace) == ("existing_selection", True)
    assert dropdowns.value("#pre") == "a"

    replaced = dropdowns.run(dropdowns.target("Preselected", "Beta", overwrite=True))

    assert codes(replaced) == {"Preselected": ("filled", None)} and dropdowns.value("#pre") == "b"
    same = dropdowns.run(dropdowns.target("Preselected", "Beta", overwrite=True))
    assert (same.fields[0].status, same.fields[0].can_replace) == ("skipped", False)  # already what was approved


def test_a_dropdown_whose_options_changed_after_inspection_is_not_filled(dropdowns: Tab) -> None:
    prepared = dropdowns.target("Country", "Canada")
    dropdowns.js("document.querySelector('#country').add(new Option('Mexico', 'MX'))")

    result = dropdowns.run(prepared)

    assert codes(result) == {"Country": ("skipped", "changed")} and dropdowns.value("#country") == ""


def test_a_dropdown_that_lost_an_option_or_changed_its_label_is_not_filled(dropdowns: Tab) -> None:
    prepared = [dropdowns.target("Country", "Canada"), dropdowns.target("How did you hear about us?", "Website")]
    dropdowns.js("document.querySelector('#country').remove(3)")
    dropdowns.js("document.querySelector('#source').options[2].text = 'Web'")

    result = dropdowns.run(*prepared)

    assert all(f.code == "changed" for f in result.fields)
    assert dropdowns.value("#country") == "" and dropdowns.value("#source") == ""


def test_a_dropdown_disabled_after_inspection_is_not_filled(dropdowns: Tab) -> None:
    prepared = dropdowns.target("Country", "Canada")
    dropdowns.js("document.querySelector('#country').disabled = true")

    result = dropdowns.run(prepared)

    assert codes(result) == {"Country": ("skipped", "not_fillable")} and dropdowns.value("#country") == ""


def test_a_dropdown_hidden_after_inspection_makes_the_form_a_different_one(dropdowns: Tab) -> None:
    prepared = dropdowns.target("Need sponsorship?", "Yes")
    dropdowns.js("document.querySelector('#visa').style.display = 'none'")

    with pytest.raises(AutofillRefusedError, match="changed"):  # a hidden field is not on the form that was inspected
        dropdowns.run(prepared)

    assert dropdowns.value("#visa") == ""


def test_a_page_that_resets_the_dropdown_is_reported_as_not_filled(dropdowns: Tab) -> None:
    dropdowns.js("document.querySelector('#country').addEventListener('change', (e) => { e.target.selectedIndex = 0 })")

    result = dropdowns.run(dropdowns.target("Country", "Canada"))

    assert (result.fields[0].status, result.fields[0].code, result.filled) == ("skipped", "failed", 0)


# ----------------------------------------------------------------------------- radio buttons


def test_radio_groups_are_filled_by_label_value_and_unique_case_insensitive_match(radios: Tab) -> None:
    result = radios.run(
        radios.target("Willing to relocate?", "No"),  # exact label
        radios.target("Case check", "maybe"),  # unique case-insensitive label
        radios.target("Sponsor?", "Yes"),  # labelled by aria-label, found by its id
    )

    assert codes(result) == {"Willing to relocate?": ("filled", None), "Case check": ("filled", None), "Sponsor?": ("filled", None)}
    assert (radios.checked("relocate"), radios.checked("case"), radios.checked("sponsor")) == ("no", "a", "y")
    assert "change:rel_no" in radios.events()


def test_a_radio_group_is_filled_by_exact_value(radios: Tab) -> None:
    result = radios.run(radios.target("Willing to relocate?", "yes"))  # equals the value "yes" (and, ignoring case, the label)

    assert codes(result) == {"Willing to relocate?": ("filled", None)} and radios.checked("relocate") == "yes"


def test_radio_answers_that_do_not_match_exactly_check_nothing(radios: Tab) -> None:
    result = radios.run(
        radios.target("Willing to relocate?", "Maybe"),
        radios.target("Twins", "Same"),  # two identical labels
        radios.target("Disabled choices", "Available"),  # a disabled choice
        radios.target("Prefer remote work?", "first"),  # a position, not a choice
    )

    assert codes(result) == {
        "Willing to relocate?": ("skipped", "no_matching_option"),
        "Twins": ("skipped", "ambiguous_option"),
        "Disabled choices": ("skipped", "no_matching_option"),
        "Prefer remote work?": ("skipped", "no_matching_option"),
    }
    assert (radios.checked("relocate"), radios.checked("twins"), radios.checked("dis")) == (None, None, None)
    assert radios.checked("remote") == "2"  # untouched
    assert not [e for e in radios.events() if e.startswith(("click", "change"))]


def test_an_existing_radio_selection_is_kept_until_the_user_confirms(radios: Tab) -> None:
    kept = radios.run(radios.target("Prefer remote work?", "On-site"))

    assert (kept.fields[0].code, kept.fields[0].can_replace) == ("existing_selection", True)
    assert radios.checked("remote") == "2"

    replaced = radios.run(radios.target("Prefer remote work?", "On-site", overwrite=True))

    assert codes(replaced) == {"Prefer remote work?": ("filled", None)} and radios.checked("remote") == "3"
    same = radios.run(radios.target("Prefer remote work?", "On-site", overwrite=True))
    assert (same.fields[0].status, same.fields[0].can_replace) == ("skipped", False)


def test_a_radio_group_whose_choices_changed_after_inspection_is_not_filled(radios: Tab) -> None:
    prepared = [radios.target("Willing to relocate?", "Yes"), radios.target("Case check", "No")]
    radios.js(
        "const r = document.createElement('input'); r.type = 'radio'; r.name = 'relocate'; r.id = 'rel_maybe'; r.value = 'maybe';"
        "const l = document.createElement('label'); l.append(r, ' Maybe'); document.querySelector('#rel_no').closest('fieldset').append(l)"
    )
    radios.js("document.querySelector('#case_b').parentElement.lastChild.textContent = ' Nope'")

    result = radios.run(*prepared)

    assert codes(result) == {"Willing to relocate?": ("skipped", "changed"), "Case check": ("skipped", "changed")}
    assert radios.checked("relocate") is None and radios.checked("case") is None


def test_a_radio_group_that_vanished_stops_autofill(radios: Tab) -> None:
    prepared = radios.target("Willing to relocate?", "Yes")
    radios.js("document.querySelector('#rel_yes').closest('fieldset').remove()")

    with pytest.raises(AutofillRefusedError, match="changed"):
        radios.run(prepared)


def test_a_hidden_styled_radio_input_is_skipped_not_forced(radios: Tab) -> None:
    result = radios.run(radios.target("Styled", "Morning"))

    assert (result.fields[0].status, result.fields[0].code) == ("skipped", "no_matching_option")
    assert radios.checked("styled") is None and not [e for e in radios.events() if e.startswith("click")]


def test_consent_and_self_identification_radio_groups_are_never_filled(radios: Tab) -> None:
    result = radios.run(
        radios.target("I acknowledge and consent to the privacy policy", "Yes"),
        radios.target("Gender", "Female"),
    )

    assert codes(result) == {
        "I acknowledge and consent to the privacy policy": ("skipped", "consent"),
        "Gender": ("skipped", "self_identification"),
    }
    assert (radios.checked("ack"), radios.checked("gender")) == (None, None)


# ----------------------------------------------------------------------------- the page and the form


def test_nothing_but_the_chosen_controls_is_ever_touched(dropdowns: Tab, radios: Tab) -> None:
    dropdowns.run(dropdowns.target("First Name", "Alex"), dropdowns.target("Country", "Canada"), dropdowns.target("Need sponsorship?", "No"))
    radios.run(radios.target("Willing to relocate?", "Yes"), radios.target("Prefer remote work?", "On-site", overwrite=True))

    for tab in (dropdowns, radios):
        assert tab.js("window.__submitted") is False  # the form was never submitted
        assert not [e for e in tab.events() if "submit_button" in e or "terms" in e or "resume" in e or e.startswith(("submit", "keydown"))]
        assert tab.js("document.querySelector('#resume').files.length") == 0  # nothing uploaded
        assert tab.js("document.querySelector('#terms').checked") is False  # the consent checkbox untouched
        assert tab.page.url == tab.inspection.page_url  # never navigated
    # the only clicks are the two radio buttons that were chosen
    assert [e for e in radios.events() if e.startswith("click")] == ["click:rel_yes", "click:remote"]
    assert not [e for e in dropdowns.events() if e.startswith("click")]  # dropdowns are chosen without clicking anything


def test_a_form_that_gained_a_field_is_refused_before_any_choice(dropdowns: Tab) -> None:
    prepared = dropdowns.target("Country", "Canada")
    dropdowns.js("document.querySelector('#application_form').insertAdjacentHTML('beforeend', '<input id=\"new_q\" type=\"text\">')")

    with pytest.raises(AutofillRefusedError, match="changed"):
        dropdowns.run(prepared)

    assert dropdowns.value("#country") == ""


def test_a_tab_that_moved_to_another_page_is_refused(dropdowns: Tab, server: str) -> None:
    prepared = dropdowns.target("Country", "Canada")
    dropdowns.page.goto(server + "/elsewhere")

    with pytest.raises(AutofillRefusedError, match="moved on"):
        dropdowns.run(prepared)


def test_a_closed_tab_is_reported_as_a_closed_browser_error(radios: Tab) -> None:
    prepared = radios.target("Willing to relocate?", "Yes")
    radios.page.close()

    with pytest.raises(BrowserClosedError):
        radios.run(prepared)


# ----------------------------------------------------------------------------- checkboxes (Step 12.1)


def test_checkbox_groups_and_single_boxes_are_ticked_exactly_as_approved(checkboxes: Tab) -> None:
    result = checkboxes.run(checkboxes.target("Skills", "Python; rust"), checkboxes.target("Open to relocation", "Checked"))

    assert codes(result) == {"Skills": ("filled", None), "Open to relocation": ("filled", None)}
    assert ticked(checkboxes) == {"sk_py", "sk_rs", "relocate", "tl_git"}  # Go untouched; the page's own Git tick kept
    assert sorted(e for e in checkboxes.events() if e.startswith("click")) == ["click:relocate", "click:sk_py", "click:sk_rs"]
    assert checkboxes.js("window.__submitted") is False and checkboxes.page.url == checkboxes.inspection.page_url


def test_an_existing_tick_is_never_cleared_and_a_conflicting_answer_changes_nothing(checkboxes: Tab) -> None:
    conflict = checkboxes.run(checkboxes.target("Tools", "Docker"))  # Git is already ticked and is not in the answer

    assert codes(conflict) == {"Tools": ("skipped", "existing_selection")} and ticked(checkboxes) == {"tl_git"}
    assert [e for e in checkboxes.events() if e.startswith("click")] == []

    added = checkboxes.run(checkboxes.target("Tools", "Git; Docker", overwrite=True))  # overwrite changes nothing: only ever adds

    assert codes(added) == {"Tools": ("filled", None)} and ticked(checkboxes) == {"tl_git", "tl_dk"}
    assert [e for e in checkboxes.events() if e.startswith("click")] == ["click:tl_dk"]  # Git was not clicked, so not unticked


def test_legal_consent_and_demographic_checkboxes_are_never_clicked_even_when_approved(checkboxes: Tab) -> None:
    result = checkboxes.run(
        checkboxes.target("I agree to the terms", "Checked"),
        checkboxes.target("I certify that everything above is true", "Checked"),
        checkboxes.target("Select all that apply", "Hispanic or Latino"),
    )

    assert [(f.status, f.code) for f in result.fields] == [("skipped", "consent"), ("skipped", "consent"), ("skipped", "self_identification")]
    assert ticked(checkboxes) == {"tl_git"} and [e for e in checkboxes.events() if e.startswith("click")] == []

    ordinary = checkboxes.run(checkboxes.target("Select all that apply", "Python 3"))  # an ordinary option of the same group is fine

    assert codes(ordinary) == {"Select all that apply": ("filled", None)} and ticked(checkboxes) == {"tl_git", "ap_p"}


def test_hidden_disabled_and_stubborn_checkboxes_are_skipped_or_reported_not_forced(checkboxes: Tab) -> None:
    result = checkboxes.run(
        checkboxes.target("Styled", "Morning"),
        checkboxes.target("Disabled choices", "Available"),
        checkboxes.target("Disabled choices", "Other"),
        checkboxes.target("Stubborn box", "Checked"),
    )

    by_label = [(f.label, f.status, f.code) for f in result.fields]
    assert by_label[0] == ("Styled", "skipped", "no_matching_option")  # its input is hidden: never forced
    assert by_label[1] == ("Disabled choices", "skipped", "no_matching_option")
    assert by_label[2][1] == "filled" and ticked(checkboxes) == {"tl_git", "dis_b"}
    assert by_label[3][1:] == ("skipped", "failed")  # the page unticked it at once: reported, not assumed
    assert checkboxes.js("document.querySelector('#revert').checked") is False
    assert checkboxes.js("window.__submitted") is False


# ----------------------------------------------------------------------------- custom dropdowns (Step 12.2)


def test_only_explicit_aria_comboboxes_and_listboxes_are_recognised_and_popups_are_not_fields(custom: Tab) -> None:
    found = {f.label: f for _, f in custom.keyed}

    assert (found["Country"].custom, found["Country"].options_unavailable) == ("combobox", True)
    assert (found["School"].custom, found["School"].options_unavailable) == ("combobox", True)
    assert (found["Level"].custom, [o.label for o in found["Level"].options]) == ("listbox", ["Junior", "Mid", "Senior"])
    assert found["Team"].custom == "combobox"  # explicit role and id: recognised (its options turn out not to be identifiable)
    assert not any("listbox" in (f.name or "") or (f.id or "").endswith("_list") for f in found.values())  # a combobox's own popup is no field
    assert "Looks like a dropdown" not in found  # a clickable element with no ARIA role is never a dropdown


def test_a_combobox_option_is_chosen_by_exact_text_and_read_back_from_aria_selected(custom: Tab) -> None:
    result = custom.run(custom.target("Country", "canada"))  # unique case-insensitive match

    assert codes(result) == {"Country": ("filled", None)}
    assert custom.js("window.__cb_country") == "Canada"
    assert custom.js("[...document.querySelectorAll('#cb_country_list [aria-selected=true]')].map((o) => o.id).join()") == "co_ca"
    clicks = [e for e in custom.events() if e.startswith("click")]
    assert clicks == ["click:cb_country", "click:co_ca", "click:cb_country", "click:cb_country"]  # open, the option, reopen to verify, close
    assert custom.js("window.__submitted") is False and custom.page.url == custom.inspection.page_url


def test_a_disabled_option_an_unknown_option_and_an_existing_selection_are_left_alone(custom: Tab) -> None:
    disabled = custom.run(custom.target("Country", "Atlantis"), custom.target("Country", "Narnia"))

    assert [(f.status, f.code) for f in disabled.fields] == [("skipped", "no_matching_option")] * 2
    assert custom.js("window.__cb_country") is None
    custom.page.evaluate("document.getElementById('co_gb').click()")  # the page's user picks the UK themselves (not through autofill)
    before = [e for e in custom.events() if e.startswith("click")]

    conflict = custom.run(custom.target("Country", "Canada"))

    assert codes(conflict) == {"Country": ("skipped", "existing_selection")}
    assert custom.js("window.__cb_country") is None or "United Kingdom" in custom.js("window.__cb_country")
    assert custom.js("document.getElementById('co_ca').getAttribute('aria-selected')") == "false"
    assert "click:co_ca" not in [e for e in custom.events()[len(before):]]


def test_a_searchable_combobox_loads_late_is_typed_into_once_and_the_choice_is_verified(custom: Tab) -> None:
    result = custom.run(custom.target("School", "Lakeside Academy"))  # not among the two options shown before typing

    assert codes(result) == {"School": ("filled", None)}
    assert custom.js("window.__school") == "Lakeside Academy"
    assert custom.js("document.getElementById('cb_school').value") == ""  # the search text is gone again
    assert "click:sc_5" in custom.events() and custom.js("window.__submitted") is False


def test_a_visible_listbox_option_is_chosen_without_opening_anything(custom: Tab) -> None:
    result = custom.run(custom.target("Level", "Senior"))

    assert codes(result) == {"Level": ("filled", None)} and custom.js("window.__level") == "Senior"
    assert [e for e in custom.events() if e.startswith("click")] == ["click:lv_s"]


def test_consent_and_unidentifiable_dropdowns_are_never_clicked_and_look_alikes_are_untouched(custom: Tab) -> None:
    result = custom.run(custom.target("I agree to the terms", "Yes"), custom.target("Team", "Platform"))

    assert codes(result) == {"I agree to the terms": ("skipped", "consent"), "Team": ("skipped", "unsupported_type")}
    clicks = [e for e in custom.events() if e.startswith("click")]
    assert "click:cb_consent" not in clicks and "click:cn_y" not in clicks  # a legal dropdown is not even opened
    assert custom.js("window.__fake_clicked") is None and custom.js("window.__cb_noid") is None  # the unidentifiable one: no option clicked
    assert custom.js("document.querySelector('#cb_noid_list').hidden") is True  # and it was closed again
