"""What the multi-step workflow must never do: submit, press Enter, click anything but a verified next-step
control, accept consent, get past a CAPTCHA, or leave the application's website on its own."""

from __future__ import annotations

import ast
import itertools
import re
from collections import Counter
from pathlib import Path

import pytest

import src.browser.autofill as autofill
import src.browser.navigation as navigation
import src.browser.upload as upload
import src.browser.validation as validation
from fake_playwright import Rig
from src.browser.inspection import COLLECTOR_JS
from src.browser.manager import BrowserManager
from src.browser.workflow import WorkflowRefusedError, control_role
from wizard import BASE, Step, Wizard, button, element, next_button, personal_step, questions_step, review_step, three_step_application

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

#: Every call in the project's own code that can act on a web page, and how many there are of each. Anything
#: new has to be added here on purpose: this is the whole of what the app can ever do to a page.
EXPECTED_PAGE_ACTIONS = {
    ("browser/autofill.py", "fill"): 1,
    ("browser/autofill.py", "select_option"): 1,
    ("browser/autofill.py", "check"): 1,
    ("browser/autofill.py", "click"): 1,  # Step 12.2: one verified custom dropdown, or one of its verified options (_click_once)
    ("browser/upload.py", "set_input_files"): 1,
    ("browser/navigation.py", "click"): 1,
    ("browser/session.py", "goto"): 2,  # opening the application tab: open() and open_tab()
}
PAGE_ACTIONS = frozenset(
    {"click", "dblclick", "fill", "press", "press_sequentially", "check", "uncheck", "set_checked", "select_option",
     "set_input_files", "dispatch_event", "hover", "tap", "focus", "blur", "drag_to", "submit", "requestSubmit",
     "goto", "reload", "go_back", "go_forward", "evaluate_handle", "add_init_script", "route", "expose_function",
     "set_content", "set_extra_http_headers", "add_script_tag", "wait_for_event"}  # fmt: skip
)  # note: ``type`` is not listed because it is also the name of a plain attribute everywhere; it is checked below


def page_action_calls() -> Counter:
    found: Counter = Counter()
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        relative = path.relative_to(SRC).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in PAGE_ACTIONS | {"type"}:
                if node.func.attr == "type" and not node.args and not node.keywords:
                    continue
                if node.func.attr == "wait_for_event":  # waiting for the window to close is not an action
                    continue
                found[(relative, node.func.attr)] += 1
    return found


def test_the_whole_of_what_the_app_can_do_to_a_page_is_one_short_list() -> None:
    assert dict(page_action_calls()) == EXPECTED_PAGE_ACTIONS


def test_the_only_clicks_are_the_navigation_next_button_and_a_verified_custom_dropdown_option() -> None:
    clicks = {path: count for (path, attr), count in page_action_calls().items() if attr == "click"}

    assert clicks == {"browser/navigation.py": 1, "browser/autofill.py": 1}
    autofill = (SRC / "browser" / "autofill.py").read_text(encoding="utf-8")
    assert autofill.count(".click(") == 1 and "def _click_once" in autofill
    source = (SRC / "browser" / "navigation.py").read_text(encoding="utf-8")
    assert source.count(".click(") == 1 and "def click_verified" in source


def test_nothing_in_the_project_presses_a_key_or_uses_the_mouse_or_keyboard() -> None:
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"keyboard", "mouse", "touchscreen", "press", "press_sequentially"}, (path, node.attr)


def test_nothing_calls_form_submit_or_request_submit_anywhere() -> None:
    scripts = {
        "COLLECTOR_JS": COLLECTOR_JS,
        **{f"navigation.{i}": script for i, script in enumerate(navigation.PAGE_SCRIPTS)},
        **{f"autofill.{i}": script for i, script in enumerate(autofill.PAGE_SCRIPTS)},
        **{f"upload.{i}": script for i, script in enumerate(upload.PAGE_SCRIPTS)},
        **{f"validation.{i}": script for i, script in enumerate(validation.PAGE_SCRIPTS)},
    }
    for name, script in scripts.items():
        assert not re.search(r"\.submit\s*\(|requestSubmit|\.click\s*\(|dispatchEvent|\.requestSubmit", script), name
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"""\.evaluate\(\s*["'][^"']*(submit|click)""", text, re.IGNORECASE), path


def test_the_navigation_scripts_cannot_change_a_page_or_leak_what_was_typed() -> None:
    assert navigation.PAGE_SCRIPTS == (navigation.STEP_FACTS_JS, navigation.CONTROL_STATE_JS)
    for script in navigation.PAGE_SCRIPTS:
        for forbidden in (
            ".click(", ".submit(", "requestSubmit", ".focus(", ".blur(", "dispatchEvent", "setAttribute", "removeAttribute",
            "appendChild", "insertBefore", ".remove(", "scrollIntoView", ".scroll", "fetch(", "XMLHttpRequest", "sendBeacon",
            "window.open", "localStorage", "sessionStorage", "document.cookie", "location.href =", "location =", "execCommand",
            ".select(", ".reset(", ".write(", "innerHTML =", "contentDocument", "contentWindow", "postMessage", "eval(",
            ".value", ".checked", ".files", ".selected",
        ):  # fmt: skip
            assert forbidden not in script, forbidden
        assert not re.search(r"\.(innerText|textContent|innerHTML|outerHTML|href|src|disabled|hidden|className|id|name|type)\s*=(?!=)", script)
        assert not re.search(r"\blocation\s*=(?!=)", script)


def test_the_navigation_module_can_only_ever_click_one_verified_button() -> None:
    source = (SRC / "browser" / "navigation.py").read_text(encoding="utf-8")

    called = {n.func.attr for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert called & (PAGE_ACTIONS | {"type"}) == {"click"}  # of everything that can act on a page, only the one click
    # the click has exactly one caller, and it passes a locator that verify_next returned
    manager = (SRC / "browser" / "manager.py").read_text(encoding="utf-8")
    assert manager.count("click_verified(") == 1 and manager.count("verify_next(") == 1
    assert manager.index("verify_next(") < manager.index("click_verified(")
    for forbidden in (".click(", ".fill(", ".press(", ".submit", "set_input_files"):
        assert forbidden not in manager, forbidden


def test_the_workflow_module_never_touches_a_browser_a_file_the_database_or_the_ai() -> None:
    tree = ast.parse((SRC / "browser" / "workflow.py").read_text(encoding="utf-8"))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    imported |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}

    assert not {m for m in imported if m.startswith(("playwright", "src.storage", "src.profile", "src.documents", "sqlite3", "openai", "pathlib", "os", "shutil", "src.answer_generation"))}
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id in ("open", "Path")]


def test_there_is_no_way_to_ask_the_app_to_submit_and_the_status_can_never_say_it_did() -> None:
    from src.api.app import create_app

    schema = create_app().openapi()
    submit_paths = [p for p in schema["paths"] if re.search(r"submit", p, re.IGNORECASE)]
    status = schema["components"]["schemas"]["WorkflowStatus"]["properties"]

    assert submit_paths == []
    assert status["submitted"]["const"] is False and status["submission_supported"]["const"] is False
    assert schema["components"]["schemas"]["AdvanceResponse"]["properties"]["submitted"]["const"] is False
    assert "submitted" not in status["status"]["enum"]
    advance_request = schema["components"]["schemas"]["AdvanceRequest"]
    assert set(advance_request["properties"]) == {"confirm", "step_fingerprint", "skip_unprocessed"}
    assert advance_request["properties"]["confirm"]["const"] is True and advance_request["additionalProperties"] is False


# ----------------------------------------------------------------------------- behaviour on the fake browser


class Setup:
    def __init__(self, tmp_path: Path, wizard: Wizard) -> None:
        self.rig = Rig(tmp_path / "work" / "browser-profile")
        self.manager = BrowserManager(lambda: self.rig.settings, starter=self.rig.starter, idle_check_seconds=30)
        self.wizard = wizard
        self.context = self.rig.playwright.context

    def inspect(self) -> None:
        self.manager.open_url(BASE)
        self.wizard.attach(self.context.pages[0])
        self.manager.inspect_url(BASE)

    def advance(self):
        step = self.manager.workflow_status(BASE).current_step
        return self.manager.advance_url(BASE, step_fingerprint=step.fingerprint, approved={}, uploads={}, skip_unprocessed=True)

    def clicked(self) -> list[str]:
        return [text for _, text in self.context.clicked]


@pytest.fixture
def setup_for(tmp_path: Path):
    created: list[Setup] = []

    def build(wizard: Wizard) -> Setup:
        setup = Setup(tmp_path / f"case{len(created)}", wizard)
        created.append(setup)
        return setup

    yield build
    for setup in created:
        setup.manager.close()


def test_a_full_walk_through_the_application_clicks_only_next_buttons_and_never_navigates_by_itself(setup_for) -> None:
    setup = setup_for(three_step_application())
    setup.inspect()
    setup.advance()
    setup.advance()

    assert setup.clicked() == ["Next", "Continue"]
    page = setup.context.pages[0]
    assert page.visited == [BASE] and len(setup.context.pages) == 1  # one navigation (opening it); no other tab
    assert setup.context.forbidden == [] and setup.context.filled == [] and setup.context.uploaded == []
    assert setup.context.checked == [] and setup.context.selected == []
    status = setup.manager.workflow_status(BASE)
    assert status.status == "awaiting_review" and status.submitted is False


def test_the_only_scripts_ever_run_in_a_page_are_the_two_read_only_collectors(setup_for) -> None:
    setup = setup_for(three_step_application())
    setup.inspect()
    setup.advance()
    frame = setup.context.pages[0].main_frame

    assert {script for script, _ in frame.evaluations} == {COLLECTOR_JS}
    assert len(frame.step_evaluations) >= 1  # the step facts are the other read-only script (the fake keeps them apart)


POOL = [
    ("Back", {}), ("Cancel", {}), ("Save draft", {}), ("Next", {}), ("Continue", {}), ("Submit", {"type": "submit"}),
    ("Apply now", {"type": "submit"}), ("Finish", {}), ("Complete application", {}), ("Done", {}), ("Confirm", {}),
    ("Next", {"visible": False}), ("Next", {"in_scope": False, "form": -1}), ("Next", {"id": "submit"}),
]  # fmt: skip


@pytest.mark.parametrize("size", [1, 2, 3])
def test_whatever_buttons_a_page_has_only_a_next_button_is_ever_clicked(setup_for, size: int) -> None:
    """Every combination of up to three buttons from a pool of look-alikes: a click only ever lands on a next-step control."""
    for combination in itertools.combinations(range(len(POOL)), size):
        controls = []
        for i in combination:
            text, extra = POOL[i]
            controls.append(button(text, **{"_to": "+1", **extra}))
        step = personal_step()
        step.controls = controls
        setup = setup_for(Wizard([step, questions_step()]))
        setup.inspect()
        try:
            setup.advance()
        except WorkflowRefusedError:
            pass
        for page, text in setup.context.clicked:
            clicked = [c for c in controls if c["text"] == text and c["visible"] and c["in_scope"]]
            assert clicked and all(control_role(_raw(c)) == "next" for c in clicked), (combination, text)
        assert setup.context.forbidden == []


def _raw(control: dict):
    from src.browser.workflow import RawControl

    return RawControl.model_validate({**control, "index": 0})


def test_a_consent_or_certification_is_never_ticked_or_chosen_on_any_step(setup_for) -> None:
    consent = Step(
        BASE + "#consent",
        [
            element(id="agree", name="agree", type="checkbox", label="I agree to the terms and conditions"),
            element(id="certify", name="certify", type="checkbox", label="I certify that everything above is true"),
        ],
        [button("Back", _to="-1"), next_button("Continue")],
        facts={"step_markers": 1},
    )
    setup = setup_for(Wizard([personal_step(), consent, review_step()]))
    setup.inspect()
    setup.advance()
    setup.advance()

    assert setup.context.checked == [] and setup.context.filled == []  # the workflow never ticks anything
    assert setup.clicked() == ["Next", "Continue"]


def test_a_captcha_is_never_clicked_or_solved_and_the_workflow_waits_for_the_user(setup_for) -> None:
    step = personal_step()
    step.facts = {**step.facts, "captcha": True}
    setup = setup_for(Wizard([step, questions_step()]))
    setup.inspect()

    with pytest.raises(WorkflowRefusedError):
        setup.advance()

    assert setup.clicked() == [] and setup.context.forbidden == []
    # once the user has dealt with it in the browser and the page no longer shows one, inspecting again carries on
    step.facts = {k: v for k, v in step.facts.items() if k != "captcha"}
    setup.manager.inspect_url(BASE)
    assert setup.manager.workflow_status(BASE).can_advance is True


def test_the_workflow_does_not_look_inside_captcha_frames() -> None:
    for script in navigation.PAGE_SCRIPTS:
        assert "contentDocument" not in script and "contentWindow" not in script and "postMessage" not in script
        assert not re.search(r"(?<![\w\"'/.*-])(grecaptcha|hcaptcha|turnstile)\s*\.", script)  # it only looks for the widgets, never calls them


def test_nothing_leaves_the_application_website_without_the_user(setup_for) -> None:
    setup = setup_for(three_step_application())
    setup.inspect()

    def leave(page):
        page.url = "https://phishing.example.net/apply"

    setup.wizard.steps[0].controls = [next_button("Next", to=None, _on_click=leave)]
    outcome = setup.advance()

    assert outcome.workflow.reason == "external_redirect"
    page = setup.context.pages[0]
    assert page.visited == [BASE]  # the app itself never navigated anywhere else
    with pytest.raises(WorkflowRefusedError):
        setup.advance()
    assert setup.clicked() == ["Next"]


def test_a_final_review_page_is_a_dead_end_for_the_app(setup_for) -> None:
    setup = setup_for(three_step_application())
    setup.inspect()
    setup.advance()
    setup.advance()

    for _ in range(3):
        with pytest.raises(WorkflowRefusedError):
            setup.advance()

    assert "Submit application" not in setup.clicked() and setup.clicked() == ["Next", "Continue"]
    assert setup.manager.workflow_status(BASE).status == "awaiting_review"
