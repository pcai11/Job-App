"""Moving a multi-step application to its next step: the page facts and the one click.

Two things live here, both narrow:

* ``STEP_FACTS_JS`` / ``CONTROL_STATE_JS``: short, read-only page scripts. They report what the buttons on
  the page say and which form they belong to, what the headings say, and whether the page shows a review
  section, step indicators or a CAPTCHA. They never click, type, focus, scroll, submit, fetch or modify the
  page, and never read what was typed into a field. What the facts *mean* is decided in plain Python in
  ``src.browser.workflow``.
* ``click_next``: the only place in the project that clicks anything. It clicks exactly one button, and only
  one that the workflow verified as the next-step control: a standard ``<button>`` / ``<input type=button|submit>``
  inside the application's own form, that says Next / Continue (exact wording, not Submit/Apply/Finish/...),
  is visible and enabled, sends the form nowhere of its own, and is the only such control on the page. The
  control is read again immediately before the click and must still be exactly that control.

It never presses a key, never calls ``form.submit()`` / ``requestSubmit()``, never runs script that clicks,
never follows a link, and never opens a page. A final submit control is only counted as evidence that a page
is the end of the application.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from src.application_answers import form_fingerprint
from src.browser.autofill import same_page
from src.browser.inspection import (
    ApplicationInspection,
    LOAD_TIMEOUT_MS,
    InspectionError,
    _adapter_for_url,
    _all_scope_selectors,
    _check_inspectable,
    build_inspection,
    collect_frame_pairs,
)
from src.browser.session import BrowserClosedError, is_browser_closed_error
from src.browser.workflow import (
    UNAVAILABLE,
    PageAssessment,
    RawControl,
    RawStepFrame,
    WorkflowRefusedError,
    assess_page,
    control_role,
    next_problem,
)

#: The standard button-like controls (and the only ones that may ever be clicked).
NAV_CANDIDATE_SELECTOR = 'button, input[type="button"], input[type="submit"]'
CLICK_TIMEOUT_MS = 5_000
#: After the click, how long to wait for the page to change (single-page apps change without loading).
CHANGE_POLLS = 12
CHANGE_POLL_MS = 400

# Shared by both scripts. READ-ONLY: it reads attributes, text and layout only.
_HELPERS_JS = r"""
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const clip = (s, n) => norm(s).slice(0, n);
  const isVisible = (el) => {
    try {
      if (typeof el.checkVisibility === 'function') {
        return el.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true });
      }
    } catch (e) { /* fall through to the layout check */ }
    return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  };
  const byIds = (ids) => (ids || '').split(/\s+/).filter(Boolean)
    .map((id) => { const n = document.getElementById(id); return n ? clip(n.textContent, 200) : ''; })
    .filter(Boolean).join(' ');
  const forms = Array.from(document.forms);

  // The application's own form(s): the same scope the inspection reads.
  let roots = [];
  for (const selector of options.scopeSelectors || []) {
    let found = [];
    try { found = Array.from(document.querySelectorAll(selector)); } catch (e) { continue; }
    roots.push(...found);
  }
  if (!roots.length) roots = Array.from(document.forms);
  if (!roots.length) roots = [document.body || document.documentElement];
  const inScope = (node) => roots.some((r) => r === node || r.contains(node) || node.contains(r));

  const controlFacts = (el, index) => {
    const tag = el.tagName.toLowerCase();
    const formControl = tag === 'button' || tag === 'input';
    const owner = formControl ? el.form : null;
    const popup = (el.getAttribute('aria-haspopup') || '').toLowerCase();
    return {
      index: index,
      tag: tag,
      type: formControl ? String(el.type || '').toLowerCase() : '',
      text: tag === 'input' ? clip(el.getAttribute('value'), 200) : clip(el.innerText || el.textContent, 200),
      aria_label: clip(el.getAttribute('aria-label') || byIds(el.getAttribute('aria-labelledby')), 200),
      name: el.getAttribute('name') || '',
      id: el.id || '',
      form: owner ? forms.indexOf(owner) : -1,
      foreign_form: !!owner && owner !== el.closest('form'),
      in_scope: inScope(el),
      visible: isVisible(el),
      disabled: el.disabled === true || el.getAttribute('aria-disabled') === 'true',
      formaction: el.hasAttribute('formaction'),
      formtarget: el.hasAttribute('formtarget'),
      popup: !!popup && popup !== 'false',
    };
  };
"""

# Runs in the page via ``frame.evaluate``. READ-ONLY (a test checks this source).
STEP_FACTS_JS = (
    r"""
(options) => {"""
    + _HELPERS_JS
    + r"""
  const MAX_CONTROLS = 200;
  const SKIPPED_TYPES = new Set(['hidden', 'submit', 'button', 'image', 'reset']);

  // Which forms hold the application's visible fields (as the inspection counts them).
  const fieldForms = new Set();
  let password = false;
  for (const f of document.querySelectorAll('input, select, textarea')) {
    const type = f.tagName === 'INPUT' ? (f.getAttribute('type') || 'text').toLowerCase() : '';
    if (type === 'password' && isVisible(f)) password = true;
    if (SKIPPED_TYPES.has(type) || f.getAttribute('aria-hidden') === 'true') continue;
    let visible = isVisible(f);
    if (!visible && (type === 'radio' || type === 'checkbox' || type === 'file')) {
      visible = (!!f.labels && Array.from(f.labels).some(isVisible))
        || (!!f.parentElement && isVisible(f.parentElement));
    }
    if (!visible || !f.form || !inScope(f.form)) continue;
    fieldForms.add(forms.indexOf(f.form));
  }

  // Buttons: the standard ones with their position (so one can be found again), then links and
  // role=button elements, which are only ever counted as evidence and never clicked.
  const standard = Array.from(document.querySelectorAll('button, input[type="button"], input[type="submit"]'));
  const controls = [];
  let truncated = false;
  standard.forEach((el, i) => {
    if (controls.length >= MAX_CONTROLS) { truncated = true; return; }
    controls.push(controlFacts(el, i));
  });
  for (const el of document.querySelectorAll('a[href], [role="button"], input[type="image"]')) {
    if (controls.length >= MAX_CONTROLS * 2) { truncated = true; break; }
    if (standard.includes(el)) continue;
    const facts = controlFacts(el, -1);
    if (facts.visible && facts.in_scope) controls.push(facts);
  }

  const headings = [];
  for (const h of document.querySelectorAll('h1, h2, h3, legend, [role="heading"]')) {
    if (headings.length >= 20) break;
    if (!isVisible(h)) continue;
    const t = clip(h.innerText || h.textContent, 150);
    if (t) headings.push(t);
  }

  // Review / summary sections: a container that calls itself that AND lists label/value rows.
  const NAMED = /(^|[\s_-])(review|summary|confirmation|confirm)([\s_-]|$)/i;
  const countedRows = new Set();
  let reviewSections = 0;
  const candidates = document.querySelectorAll(
    '[id*="review" i], [class*="review" i], [id*="summary" i], [class*="summary" i], '
    + '[id*="confirm" i], [class*="confirm" i], [aria-label*="review" i], [aria-label*="summary" i]');
  for (const el of Array.from(candidates).slice(0, 60)) {
    const name = (el.id || '') + ' ' + (typeof el.className === 'string' ? el.className : '') + ' '
      + (el.getAttribute('aria-label') || '');
    if (!NAMED.test(name) || !isVisible(el)) continue;
    const rows = Array.from(el.querySelectorAll('dt, th')).filter((r) => !countedRows.has(r) && isVisible(r));
    if (rows.length < 2) continue;
    rows.forEach((r) => countedRows.add(r));
    reviewSections += 1;
  }

  // Step indicators: progress bars, steppers, aria-current="step".
  const markerSelector = '[aria-current="step"], [role="progressbar"], progress, [class*="stepper" i], '
    + '[class*="wizard" i], ol[class*="step" i], ul[class*="step" i], [data-step], [data-current-step]';
  const markers = Array.from(document.querySelectorAll(markerSelector)).filter(isVisible);
  const current = Array.from(document.querySelectorAll('[aria-current="step"]')).find(isVisible);

  // CAPTCHA / bot-challenge widgets that are actually showing (an invisible badge is not one).
  const CAPTCHA = ['iframe[src*="recaptcha/api2/anchor"]', 'iframe[src*="recaptcha/api2/bframe"]',
    'iframe[src*="recaptcha/enterprise/anchor"]', 'iframe[src*="recaptcha/enterprise/bframe"]',
    'iframe[src*="hcaptcha.com"]', 'iframe[src*="challenges.cloudflare.com"]', 'iframe[src*="arkoselabs.com"]',
    'iframe[src*="funcaptcha"]', '.g-recaptcha', '.h-captcha', '.cf-turnstile', '#cf-challenge-running',
    '#challenge-form', '#px-captcha'];
  let captcha = false;
  for (const selector of CAPTCHA) {
    for (const el of document.querySelectorAll(selector)) {
      const src = (el.getAttribute('src') || '').toLowerCase();
      if (/size=invisible|badge=/.test(src) || el.getAttribute('data-size') === 'invisible') continue;
      if (isVisible(el)) { captcha = true; break; }
    }
    if (captcha) break;
  }

  return {
    frame_url: location.href,
    title: document.title,
    headings: headings,
    controls: controls,
    field_forms: Array.from(fieldForms),
    review_sections: reviewSections,
    summary_rows: countedRows.size,
    step_markers: markers.length,
    step_label: current ? clip(current.innerText || current.textContent, 150) : '',
    captcha: captcha,
    password: password,
    button_count: standard.length,
    truncated: truncated,
  };
}
"""
)

# Runs on the one element about to be clicked, to confirm it is still exactly the control that was verified.
CONTROL_STATE_JS = (
    r"""
(el, options) => {"""
    + _HELPERS_JS
    + r"""
  return controlFacts(el, options.index);
}
"""
)

#: Every script this module runs in a page (a test checks each for anything that could change one).
PAGE_SCRIPTS = (STEP_FACTS_JS, CONTROL_STATE_JS)


class NavigationRefusedError(WorkflowRefusedError):
    """The click was not made because the control was not (or no longer) the verified next-step control."""


# ----------------------------------------------------------------------------- reading


def collect_step_facts(page: Any) -> list[tuple[Any, RawStepFrame]]:
    """Read the step facts of the page's main frame and of embedded application-system frames only.

    Returns each frame with its facts. A frame that could not be read is left out. Raises
    ``BrowserClosedError`` if the browser went away and ``InspectionError`` if the main frame could not
    be read (the caller then treats the page's buttons as unknown, which never allows moving on).
    """
    main = page.main_frame
    targets = [main] + [f for f in page.frames if f is not main and _adapter_for_url(f.url) is not None]
    pairs: list[tuple[Any, RawStepFrame]] = []
    for frame in targets:
        try:
            payload = frame.evaluate(STEP_FACTS_JS, {"scopeSelectors": _all_scope_selectors()})
            pairs.append((frame, RawStepFrame.model_validate(payload)))
        except ValidationError:
            if frame is main:
                raise InspectionError("The page's buttons could not be read.") from None
        except Exception as exc:
            if is_browser_closed_error(exc):
                raise BrowserClosedError("The browser window was closed.") from exc
            if frame is main:
                raise InspectionError("The page's buttons could not be read.") from exc
    return pairs


def assess_live_page(page: Any, inspection: ApplicationInspection) -> tuple[PageAssessment, list[tuple[Any, RawStepFrame]]]:
    """The assessment of the page as it is now. Anything unreadable gives the cautious "unknown" assessment."""
    try:
        pairs = collect_step_facts(page)
    except BrowserClosedError:
        raise
    except InspectionError:
        return UNAVAILABLE, []
    if not same_page(page.url, inspection.page_url):
        return UNAVAILABLE, []  # the page moved while it was being read: these facts belong to another page
    return assess_page([raw for _, raw in pairs], inspection), pairs


def read_form(page: Any, requested_url: str) -> tuple[ApplicationInspection, list[tuple[Any, Any]]]:
    """Read the application form of the page again (the same read-only collector as inspection)."""
    _check_inspectable(page.url)
    pairs = collect_frame_pairs(page)
    inspection = build_inspection(
        [raw for _, raw in pairs],
        requested_url=requested_url,
        page_url=page.url,
        page_title=None,
        opened_new_tab=False,
    )
    return inspection, pairs


# ----------------------------------------------------------------------------- the one click


def verify_next(frames: list[tuple[Any, RawStepFrame]], assessment: PageAssessment) -> Any:
    """The page's locator for the verified next-step control, after reading it once more. Clicks nothing.

    Raises ``NavigationRefusedError`` when that control is not (or no longer) exactly the control that was verified.
    ``frames`` is what ``collect_step_facts`` just returned for the page; ``assessment`` is its verified result.
    """
    expected = assessment.next_control
    if assessment.next_status != "verified" or expected is None or not 0 <= assessment.next_frame < len(frames):
        raise NavigationRefusedError("no_next_control", "There is no verified next-step control, so nothing was clicked.")
    frame, facts = frames[assessment.next_frame]
    if control_role(expected) != "next" or next_problem(expected, field_forms=set(facts.field_forms), step_markers=facts.step_markers):
        raise NavigationRefusedError("no_next_control", "The next-step control is not one that may be used, so nothing was clicked.")

    candidates = frame.locator(NAV_CANDIDATE_SELECTOR)
    if candidates.count() != facts.button_count:
        raise NavigationRefusedError("changed", "The buttons on the page changed while they were being read, so nothing was clicked.")
    target = candidates.nth(expected.index)
    try:
        live = RawControl.model_validate(
            target.evaluate(CONTROL_STATE_JS, {"index": expected.index, "scopeSelectors": _all_scope_selectors()})
        )
    except ValidationError:
        raise NavigationRefusedError("changed", "The button on the page is not the one that was verified, so nothing was clicked.") from None
    if live.model_dump() != expected.model_dump():
        raise NavigationRefusedError("changed", "The button on the page is not the one that was verified, so nothing was clicked.")
    return target


def click_verified(target: Any) -> None:
    """Click the control ``verify_next`` returned, once. The only click in the project."""
    target.click(timeout=CLICK_TIMEOUT_MS)


def wait_for_change(page: Any, requested_url: str, before_url: str, before_fingerprint: str) -> None:
    """After the click, give the page time to change: a new address, or a different form. Reads only."""
    try:
        page.wait_for_load_state("domcontentloaded", timeout=LOAD_TIMEOUT_MS)
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise BrowserClosedError("The browser window was closed.") from exc
    for _ in range(CHANGE_POLLS):
        try:
            if not same_page(page.url, before_url):
                return
            inspection, _pairs = read_form(page, requested_url)
            if form_fingerprint(inspection.fields) != before_fingerprint:
                return
        except Exception as exc:
            if is_browser_closed_error(exc):
                raise BrowserClosedError("The browser window was closed.") from exc
            # the page is in the middle of changing: look again
        page.wait_for_timeout(CHANGE_POLL_MS)
