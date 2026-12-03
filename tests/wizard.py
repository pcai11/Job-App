"""Test helpers: a fake multi-step application running on the fake Playwright.

``Step`` describes one page (its fields, its buttons, its headings). A ``Wizard`` attaches to a fake tab and
plays the steps: clicking a button whose ``_to`` is ``"+1"`` (or a step number) shows that step, the way a
site that moves on without a full reload would. Nothing is real: no browser starts, and the page records every
click, fill and upload.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from fake_playwright import FakePage

BASE = "https://boards.greenhouse.io/example/jobs/1"


def element(**kw: Any) -> dict:
    """One form control as the inspection collector reports it (a text input in form 0 unless said otherwise)."""
    return {"tag": "input", "type": "text", "form": 0, **kw}


def button(text: str, *, type: str = "button", **kw: Any) -> dict:
    """One standard button as the step-facts script reports it: visible, enabled, in the application's form."""
    return {
        "tag": "button", "type": type, "text": text, "aria_label": "", "name": "", "id": "", "form": 0,
        "foreign_form": False, "in_scope": True, "visible": True, "disabled": False, "formaction": False,
        "formtarget": False, "popup": False, **kw,
    }  # fmt: skip


def link(text: str, **kw: Any) -> dict:
    """A link or role=button element: counted as evidence, never clickable."""
    return button(text, tag="a", type="", form=-1, **kw)


def next_button(text: str = "Next", to: str | int | None = "+1", **kw: Any) -> dict:
    return button(text, _to=to, **kw)


@dataclass
class Step:
    url: str
    elements: list[dict] = field(default_factory=list)
    controls: list[dict] = field(default_factory=list)
    title: str = "Apply"
    facts: dict = field(default_factory=dict)  # extra page facts: headings, step_markers, review_sections, captcha...

    def payload(self) -> dict:
        return {"frame_url": self.url, "title": self.title, "scope": "selector", "matched_selectors": ["#application_form"],
                "truncated": False, "elements": self.elements}  # fmt: skip


class Wizard:
    """Plays a list of steps on one fake tab."""

    def __init__(self, steps: list[Step]) -> None:
        self.steps = steps
        self.index = 0
        self.page: FakePage | None = None
        self.shown: list[int] = []
        self.on_show: Callable[[int, FakePage], None] | None = None

    def attach(self, page: FakePage, start: int = 0) -> Wizard:
        self.page = page
        self.show(start)
        return self

    def current(self) -> Step:
        return self.steps[self.index]

    def show(self, number: int) -> None:
        page = self.page
        assert page is not None
        self.index = number
        self.shown.append(number)
        step = self.steps[number]
        frame = page.main_frame
        page.url = step.url
        page.title_text = step.title
        frame.responses = [step.payload()]
        frame.evaluations.clear()
        frame.values.clear()  # a new page: nothing typed on the old one is still there
        frame.selected.clear()
        frame.checked.clear()
        frame.files.clear()
        frame.step_facts = lambda f, step=step: self._facts(step)
        if self.on_show:
            self.on_show(number, page)

    def _facts(self, step: Step) -> dict:
        controls: list[dict] = []
        position = 0
        for control in step.controls:
            control = dict(control)
            if control.get("tag") in ("button", "input") and control.get("index", 0) != -1:
                control["index"] = position
                position += 1
                target = control.pop("_to", None)
                if target is not None and "_on_click" not in control:
                    control["_on_click"] = lambda page, target=target: self.show(self._resolve(target))
            else:
                control["index"] = -1
            controls.append(control)
        forms = sorted({e.get("form", -1) for e in step.elements if e.get("form", -1) >= 0})
        facts = {"frame_url": step.url, "title": step.title, "headings": [], "controls": controls, "field_forms": forms,
                 "review_sections": 0, "summary_rows": 0, "step_markers": 0, "step_label": "", "captcha": False,
                 "password": False, "button_count": position, "truncated": False, **step.facts}  # fmt: skip
        return facts

    def _resolve(self, target: str | int) -> int:
        if isinstance(target, int):
            return target
        return self.index + int(target) if target[0] in "+-" else int(target)


# ----------------------------------------------------------------------------- ready-made applications


def personal_step(url: str = BASE, *, next_text: str = "Next") -> Step:
    return Step(
        url,
        [
            element(id="first_name", name="first_name", label="First Name *", required=True),
            element(id="last_name", name="last_name", label="Last Name *", required=True),
            element(id="email", name="email", type="email", label="Email *", required=True),
            element(id="resume", name="resume", type="file", label="Resume/CV *", required=True),
        ],
        [button("Back", _to="-1"), next_button(next_text)],
        title="Step 1",
        facts={"headings": ["Your details"], "step_markers": 1},
    )


def questions_step(url: str = BASE + "#questions") -> Step:
    return Step(
        url,
        [
            element(id="why", name="why", tag="textarea", type="", label="Why do you want to work here?"),
            element(id="website", name="website", type="url", label="Website"),
            element(id="legal", name="legal", label="Are you legally authorized to work in the US? *", required=True),
            element(id="gender", name="gender", tag="select", type="", label="Gender",
                    options=[{"label": "Male", "value": "1"}, {"label": "Female", "value": "2"}]),
        ],
        [button("Back", _to="-1"), next_button("Continue")],
        title="Step 2",
        facts={"headings": ["Questions"], "step_markers": 1},
    )


def review_step(url: str = BASE + "#review") -> Step:
    return Step(
        url,
        [element(id="agree", name="agree", type="checkbox", label="I certify that my answers are true")],
        [button("Back", _to="-1"), button("Submit application", type="submit", id="submit")],
        title="Review",
        facts={"headings": ["Review your application"], "review_sections": 1, "summary_rows": 6, "step_markers": 1},
    )


def three_step_application() -> Wizard:
    return Wizard([personal_step(), questions_step(), review_step()])
