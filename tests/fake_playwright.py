"""Fake Playwright objects for the browser tests. No browser is launched or downloaded.

The fakes record which thread each call happens on (``Trace.threads``) so tests can prove
that all Playwright work stays on one thread, and can simulate a user closing the window.
"""

import copy
import hashlib
import re
import threading
from pathlib import Path

from src.browser.autofill import LIVE_CHECK_JS, OPTION_JS, POPUP_JS, RADIO_GROUP_JS, SELECT_STATE_JS, VERIFY_JS
from src.browser.navigation import CONTROL_STATE_JS, NAV_CANDIDATE_SELECTOR, STEP_FACTS_JS
from src.browser.upload import FILE_STATE_JS, FILE_VERIFY_JS
from src.browser.validation import CONTROL_STATE_JS as VALIDATION_CONTROL_JS
from src.browser.validation import PAGE_ERRORS_JS, RADIO_VALIDITY_JS
from src.browser.session import BrowserSession, BrowserSettings

CLOSED_MESSAGE = "Target page, context or browser has been closed"


class Trace(list):
    """An ordered event log that also remembers the threads the fakes were called on."""

    def __init__(self) -> None:
        super().__init__()
        self.threads: set[int] = set()

    def touch(self) -> None:
        self.threads.add(threading.get_ident())

    def append(self, item: str) -> None:  # type: ignore[override]
        self.touch()
        super().append(item)


EMPTY_PAGE = {"frame_url": "", "title": "", "scope": "document", "matched_selectors": [], "truncated": False, "elements": []}


class _Guarded:
    """Anything a page or frame is not supposed to be asked to do is recorded, then fails.

    Inspection is read-only, so ``fill``, ``click``, ``set_input_files``, ``press`` and the
    like must never be called. They are not implemented here; asking for one is logged in
    ``context.forbidden`` (so a test can assert the list is empty even if the code under test
    swallows the error) and raises.
    """

    context: "FakeContext"

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def forbidden(*args: object, **kwargs: object) -> None:
            self.context.forbidden.append(name)
            raise AssertionError(f"The fake browser was asked to do something forbidden: {name}()")

        return forbidden


class FakeLocator(_Guarded):
    """A locator over the controls of a fake frame that match one selector.

    Only what autofill is allowed to do exists: ``count``, ``evaluate`` and ``evaluate_all``
    (answering the read-only autofill scripts from the canned controls), ``fill``,
    ``select_option(value=...)`` and ``check``. Everything else (``click``, ``press``,
    ``set_input_files``, ``select_option`` by index or label...) is forbidden and logged by
    ``_Guarded``. A control in the canned page may carry test-only keys:
    ``_value`` (text already in it), ``_disabled``, ``_readonly``, ``_detached`` (filling it
    raises as if the element had gone away), ``_sanitize`` (the page rewrites what is typed),
    ``_rejects`` (the page discards what is typed), and ``_live_tag`` / ``_live_type`` (what the
    live check reports, when the page has changed since it was collected).

    A dropdown (``tag: select``) lists ``options`` (``label``, ``value``, and optionally
    ``disabled`` / ``hidden``) and may carry ``_selected`` (the position of the selected option;
    the first by default, as in a browser), ``_live_options`` (what the page lists now, when the
    choices changed after the page was collected) and ``_selects_other`` (the page selects a
    different option than it was asked to). Both kinds may carry ``_live_form`` (the form the live
    element is in, when it differs from the one it was collected in). A radio button (``type: radio``) has ``choice_value``,
    and may carry ``_checked``, ``_disabled``, ``_counted`` (False: the inspection would not count
    it), ``_rejects`` (the page does not keep the check) and ``_checks_other`` (the page checks its
    sibling instead).

    A file input (``type: file``) may carry ``accept``, ``multiple``, ``_file_count`` (files it
    already holds), ``_live_accept`` / ``_live_multiple`` (what the live element reports when it
    changed after collection), ``_directory`` (a folder picker), ``_counted`` (False: the
    inspection would not count it), ``_disabled``, ``_detached``, ``_live_form`` and ``_clears``
    (the page empties the input after reading the file). The only thing that can be done to it is
    ``set_input_files(files={"name", "mimeType", "buffer"}, timeout=...)``: a path, a list, or any
    other keyword is refused and logged. Each upload is recorded in ``context.uploaded`` as
    ``(frame address, selector, name, size, sha256)``: the bytes themselves are never kept.
    """

    def __init__(self, frame: "FakeFrame", selector: str, controls: list[dict]) -> None:
        self.frame, self.context, self.selector, self.controls = frame, frame.context, selector, controls

    def count(self) -> int:
        self.context.events.touch()
        self.context.raise_if_closed()
        return len(self.controls)

    def _only(self) -> dict:
        assert len(self.controls) == 1, f"strict mode violation: {self.selector} matched {len(self.controls)} elements"
        return self.controls[0]

    def _key(self) -> tuple:
        control = self._only()
        return (id(self.frame), control.get("id") or control.get("name"))

    def evaluate(self, script: str, arg: object = None) -> object:
        self.context.events.touch()
        self.context.raise_if_closed()
        control = self._only()
        value = self.frame.values.get(self._key(), control.get("_value", ""))
        if script == LIVE_CHECK_JS:
            self.context.live_checks.append(self.selector)
            visible = control.get("visible", True)
            return {
                "tag": control.get("_live_tag", control.get("tag", "")),
                "type": control.get("_live_type", control.get("type", "")),
                "visible": visible,
                "disabled": bool(control.get("_disabled")),
                "readonly": bool(control.get("_readonly")),
                "combobox": control.get("role") == "combobox" or bool(control.get("has_popup")),
                "aria_hidden": False,
                "has_value": bool(value),
            }
        if script == VERIFY_JS:
            if not value:
                return "empty"
            return "equal" if value == arg else "different"
        if script == SELECT_STATE_JS:
            self.context.live_checks.append(self.selector)
            options = control.get("_live_options", control.get("options", []))
            chosen = self.frame.selected.get(self._key(), control.get("_selected", 0 if options else -1))
            return {
                "tag": control.get("_live_tag", control.get("tag", "")),
                "multiple": bool(control.get("multiple")),
                "visible": control.get("visible", True),
                "disabled": bool(control.get("_disabled")),
                "aria_hidden": False,
                "form": control.get("_live_form", control.get("form", -1)),
                "selected_index": chosen,
                "option_count": len(options),
                "options": [
                    {"label": o.get("label", ""), "value": o.get("value"), "disabled": bool(o.get("disabled")),
                     "hidden": bool(o.get("hidden"))}
                    for o in options
                ],
            }  # fmt: skip
        if script == FILE_STATE_JS:
            self.context.live_checks.append(self.selector)
            held = self.frame.files.get(self._key(), [(f"existing{i}", 1) for i in range(control.get("_file_count", 0))])
            return {
                "tag": control.get("_live_tag", control.get("tag", "")),
                "type": control.get("_live_type", control.get("type", "")),
                "accept": control.get("_live_accept", control.get("accept", "")),
                "multiple": bool(control.get("_live_multiple", control.get("multiple", False))),
                "directory": bool(control.get("_directory")),
                "disabled": bool(control.get("_disabled")),
                "counted": control.get("_counted", True),
                "form": control.get("_live_form", control.get("form", -1)),
                "file_count": len(held),
            }
        if script == POPUP_JS:  # read-only custom dropdown state
            self.context.validation_reads.append(self.selector)
            return self._popup_state(control)
        if script == OPTION_JS:
            option = control.get("_option", {})
            return {"inside": not option.get("outside"), "role": option.get("role", "option"), "visible": not option.get("hidden"), "disabled": bool(option.get("disabled"))}
        if script == FILE_VERIFY_JS:
            held = self.frame.files.get(self._key(), [])
            if not held:
                return "empty"
            return "equal" if held == [(arg["name"], arg["size"])] else "different"
        if script == VALIDATION_CONTROL_JS:  # read-only readiness check: answers with words, never the value
            self.context.validation_reads.append(self.selector)
            return self._validation_state(control, value, arg["expected"])
        raise AssertionError("The fake browser was asked to run a script autofill does not use.")

    def _popup(self, control: dict) -> dict:
        cfg = control.get("_popup") or {}
        initial = next((o["id"] for o in cfg.get("options", []) if o.get("selected")), None)
        return self.frame.popups.setdefault(control.get("id"), {"open": False, "selected": initial, "opened_at": 0})

    def _popup_state(self, control: dict) -> dict:
        """What the custom dropdown reports: a ``_popup`` config on the control describes the widget, ``frame.popups`` its state."""
        cfg, state = control.get("_popup") or {}, self._popup(control)
        role = control.get("role", "")
        shown = role == "listbox" or state["open"]
        ready = shown and self.frame.polls - state["opened_at"] >= cfg.get("async_polls", 0)
        typed = self.frame.values.get((id(self.frame), control.get("id")), control.get("_value", ""))
        options = cfg.get("options", []) if ready else []
        if cfg.get("searchable") and typed:
            options = [o for o in options if typed.casefold() in o["label"].casefold()]
        elif cfg.get("searchable") and cfg.get("initial") is not None and state["selected"] is None:  # shows only a few until typed into
            options = [o for o in options if o["id"] in cfg["initial"]]
        tag = control.get("tag", "input")
        return {
            "tag": tag, "role": role, "label": cfg.get("_live_label", control.get("label", "")),
            "visible": control.get("visible", True), "disabled": bool(control.get("_disabled")), "readonly": bool(control.get("_readonly")),
            "expanded": None if (role == "listbox" or cfg.get("no_expanded")) else ("true" if state["open"] else "false"),
            "autocomplete": cfg.get("autocomplete", ""), "multiselectable": bool(cfg.get("multiselectable")),
            "form": control.get("_live_form", control.get("form", -1)), "has_list": shown and not cfg.get("no_list"),
            "list_id": cfg.get("list_id", f"{control.get('id')}_list"), "list_visible": shown,
            "value_empty": (not typed) if tag == "input" else None,
            "options": [
                {"id": o.get("id", ""), "label": o["label"], "value": o.get("value"), "disabled": bool(o.get("disabled")),
                 "hidden": bool(o.get("hidden")),
                 "selected": None if cfg.get("no_aria_selected") else ("true" if state["selected"] == o.get("id") else "false")}
                for o in options
            ],
        }  # fmt: skip

    def click(self, *, timeout: object = None, **kwargs: object) -> None:
        """Only a custom dropdown (to open or close it) or one of its options may be clicked, by this plain call.

        A dropdown's ``_popup`` config may say: ``rejects`` (a click on an option changes nothing), ``keeps`` False (the page
        does not keep the choice), ``closes`` False, ``async_polls`` (options arrive after that many waits), ``searchable``.
        Every click is recorded in ``context.dropdown_clicks``.
        """
        self.context.events.touch()
        self.context.raise_if_closed()
        if kwargs:
            self.context.forbidden.append("click")
            raise AssertionError("The fake browser only allows a plain click()")
        control = self._only()
        if control.get("_option_of"):
            owner = next(c for c in self.frame.current_controls() if c.get("id") == control["_option_of"])
            cfg, state, option = owner.get("_popup") or {}, self._popup(owner), control["_option"]
            if option.get("disabled") or option.get("hidden") or not state["open"] and owner.get("role") != "listbox":
                raise TimeoutError("Element is not enabled or visible")
            if not cfg.get("rejects") and cfg.get("keeps", True):
                state["selected"] = option["id"]
            if cfg.get("closes", True) and owner.get("role") != "listbox":
                state["open"] = False
                self.frame.values.pop((id(self.frame), owner.get("id")), None)
        elif control.get("_popup") is not None and control.get("role") == "combobox":
            if control.get("_disabled") or control.get("visible") is False:
                raise TimeoutError("Element is not enabled or visible")
            state = self._popup(control)
            state["open"] = not state["open"]
            state["opened_at"] = self.frame.polls
        else:
            self.context.forbidden.append("click")
            raise AssertionError("click() on something that is not a custom dropdown or one of its options")
        self.context.dropdown_clicks.append(self.selector)
        self.context.events.append(f"click {self.selector}")

    def _validation_state(self, control: dict, value: str, expected: str | None) -> dict:
        tag, type_ = control.get("_live_tag", control.get("tag", "")), control.get("_live_type", control.get("type", ""))
        typed = tag == "textarea" or (tag == "input" and type_ not in ("checkbox", "radio", "file"))
        norm = lambda text: re.sub(r"\s+", " ", text or "").strip()  # noqa: E731
        digits = lambda text: re.sub(r"\D+", "", text or "")  # noqa: E731
        state = "none"
        if typed:
            if not norm(value):
                state = "empty"
            elif expected is None:
                state = "present"
            elif value == expected:
                state = "equal"
            elif norm(value).lower() == norm(expected).lower() or (len(digits(value)) >= 7 and digits(value) == digits(expected)):
                state = "similar"
            else:
                state = "different"
        checked = self._is_checked(control)
        held = self.frame.files.get(self._key(), [(f"existing{i}", 1) for i in range(control.get("_file_count", 0))])
        missing = bool(control.get("required")) and (
            (typed and not norm(value)) or (type_ == "checkbox" and not checked) or (type_ == "file" and not held)
        )
        return {
            "tag": tag, "type": type_, "visible": control.get("visible", True), "disabled": bool(control.get("_disabled")),
            "readonly": bool(control.get("_readonly")), "aria_hidden": False,
            "combobox": control.get("role") == "combobox" or bool(control.get("has_popup")),
            "checked": checked, "will_validate": not control.get("_disabled"),
            "valid": not (control.get("_invalid") or missing), "value_missing": missing,
            "aria_invalid": bool(control.get("_aria_invalid")), "value_state": state,
        }  # fmt: skip

    def evaluate_all(self, script: str, arg: object = None) -> list[dict]:
        self.context.events.touch()
        self.context.raise_if_closed()
        if script == RADIO_VALIDITY_JS:  # read-only readiness check
            self.context.validation_reads.append(self.selector)
            none_checked = not any(self._is_checked(c) for c in self.controls)
            return [
                {"will_validate": True, "valid": not (c.get("_invalid") or (c.get("required") and none_checked)),
                 "value_missing": bool(c.get("required") and none_checked), "aria_invalid": bool(c.get("_aria_invalid"))}
                for c in self.controls
            ]  # fmt: skip
        if script != RADIO_GROUP_JS:
            raise AssertionError("The fake browser was asked to run a script autofill does not use.")
        self.context.live_checks.append(self.selector)
        return [
            {
                "tag": control.get("_live_tag", control.get("tag", "")),
                "type": control.get("_live_type", control.get("type", "")),
                "id": control.get("id", ""),
                "name": control.get("name", ""),
                "value": control.get("choice_value"),
                "label": control.get("label", ""),
                "counted": control.get("_counted", True),
                "visible": control.get("visible", True),
                "disabled": bool(control.get("_disabled")),
                "checked": self._is_checked(control),
                "form": control.get("_live_form", control.get("form", -1)),
            }
            for control in self.controls
        ]  # fmt: skip

    def _group(self, control: dict) -> tuple:
        return (id(self.frame), control.get("form", -1), control.get("name"))

    @staticmethod
    def _box(control: dict) -> tuple:
        return (control.get("id") or control.get("name"), control.get("choice_value"))

    def _is_checked(self, control: dict) -> bool:
        if control.get("type") == "checkbox":  # independent of its neighbours: ticked by the page or by autofill
            return self._box(control) in self.frame.ticked or bool(control.get("_checked"))
        chosen = self.frame.checked.get(self._group(control))
        return chosen == control.get("choice_value") if chosen is not None else bool(control.get("_checked"))

    def select_option(self, value: str | None = None, *, timeout: object = None, **kwargs: object) -> list[str]:
        """Only ``select_option(value=...)`` exists: choosing by position, label or element is refused."""
        self.context.events.touch()
        self.context.raise_if_closed()
        if kwargs or value is None:
            self.context.forbidden.append("select_option")
            raise AssertionError("The fake browser only allows select_option(value=...)")
        control = self._only()
        if control.get("tag") != "select":
            self.context.forbidden.append("select_option")
            raise AssertionError("select_option on something that is not a <select>")
        if control.get("_detached"):
            raise RuntimeError("Element is not attached to the DOM")
        if control.get("_disabled"):
            raise TimeoutError("Element is not enabled")
        options = control.get("options", [])
        matches = [i for i, o in enumerate(options) if (o.get("value") if o.get("value") is not None else o.get("label")) == value]
        if not matches:
            raise TimeoutError(f"did not find some options matching {value!r}")
        index = matches[-1]
        if control.get("_selects_other"):
            index = next(i for i in range(len(options)) if i != index)
        self.frame.selected[self._key()] = index
        self.context.selected.append((self.frame.url, self.selector, value))
        self.context.events.append(f"select {self.selector}")
        return [value]

    def set_input_files(self, files: object = None, *, timeout: object = None, **kwargs: object) -> None:
        """Only a file given as bytes with a name, to one file input: never a path, never several."""
        self.context.events.touch()
        self.context.raise_if_closed()
        if kwargs or not isinstance(files, dict) or set(files) != {"name", "mimeType", "buffer"} or not isinstance(files["buffer"], bytes):
            self.context.forbidden.append("set_input_files")
            raise AssertionError("The fake browser only allows set_input_files(files={name, mimeType, buffer})")
        control = self._only()
        if control.get("type") != "file" or control.get("tag") != "input":
            self.context.forbidden.append("set_input_files")
            raise AssertionError("set_input_files on something that is not a file input")
        if control.get("_detached"):
            raise RuntimeError("Element is not attached to the DOM")
        if control.get("_disabled"):
            raise TimeoutError("Element is not enabled")
        buffer = files["buffer"]
        if not control.get("_clears"):
            self.frame.files[self._key()] = [(files["name"], len(buffer))]
        self.context.uploaded.append((self.frame.url, self.selector, files["name"], len(buffer), hashlib.sha256(buffer).hexdigest()))
        self.context.events.append(f"upload {self.selector}")

    def check(self, *, timeout: object = None, **kwargs: object) -> None:
        """Only a radio button or a checkbox may be checked, and only by this plain call: ``force`` and friends are refused.

        A checkbox may carry ``_checked`` (ticked from the start), ``_rejects`` (the page does not keep the tick) and
        ``_unticks`` (the page unticks another box of its group when this one is ticked). ``context.checked`` records every
        check; ``frame.ticked`` is what is ticked now. Nothing here can untick: ``uncheck`` is forbidden.
        """
        self.context.events.touch()
        self.context.raise_if_closed()
        if kwargs:
            self.context.forbidden.append("check")
            raise AssertionError("The fake browser only allows a plain check()")
        control = self._only()
        if control.get("type") not in ("radio", "checkbox"):
            self.context.forbidden.append("check")
            raise AssertionError("check() on something that is not a radio button or a checkbox")
        if control.get("_detached"):
            raise RuntimeError("Element is not attached to the DOM")
        if control.get("_disabled") or control.get("visible") is False:
            raise TimeoutError("Element is not enabled or visible")
        if control.get("type") == "checkbox":
            if not control.get("_rejects"):
                self.frame.ticked.add(self._box(control))
                other = control.get("_unticks")
                if other:
                    self.frame.ticked.discard((other, next((c.get("choice_value") for c in self.frame.current_controls() if c.get("id") == other), None)))
            self.context.checked.append((self.frame.url, self.selector))
            self.context.events.append(f"check {self.selector}")
            return
        if not control.get("_rejects"):
            chosen = control.get("choice_value")
            if control.get("_checks_other"):
                chosen = next(
                    c.get("choice_value")
                    for c in self.frame.current_controls()
                    if c.get("name") == control.get("name") and c is not control
                )
            self.frame.checked[self._group(control)] = chosen
        self.context.checked.append((self.frame.url, self.selector))
        self.context.events.append(f"check {self.selector}")

    def fill(self, value: str, **kwargs: object) -> None:
        self.context.events.touch()
        self.context.raise_if_closed()
        control = self._only()
        if control.get("_detached"):
            raise RuntimeError("Element is not attached to the DOM")
        if control.get("_disabled") or control.get("_readonly"):
            raise TimeoutError("Element is not editable")
        stored = "" if control.get("_rejects") else (value.upper() if control.get("_sanitize") else value)
        self.frame.values[self._key()] = stored
        self.context.filled.append((self.frame.url, self.selector, value))
        self.context.filled_pages.append(self.frame.page)
        self.context.events.append(f"fill {self.selector}")


def default_step_facts(frame: "FakeFrame") -> dict:
    """What the step-facts script reports for a page with no buttons, headings, review section or CAPTCHA."""
    forms = sorted({c.get("form", -1) for c in frame.current_controls() if c.get("form", -1) >= 0})
    return {"frame_url": frame.url, "title": frame.page.title_text, "headings": [], "controls": [], "field_forms": forms,
            "review_sections": 0, "summary_rows": 0, "step_markers": 0, "step_label": "", "captcha": False,
            "password": False, "button_count": 0, "truncated": False}  # fmt: skip


class FakeNavTarget(_Guarded):
    """One standard button, found by position. The only things a button can be asked: its facts, and one click."""

    def __init__(self, frame: "FakeFrame", control: dict) -> None:
        self.frame, self.context, self.control = frame, frame.context, control

    def evaluate(self, script: str, arg: object = None) -> dict:
        self.context.events.touch()
        self.context.raise_if_closed()
        if script != CONTROL_STATE_JS:
            raise AssertionError("The fake browser was asked to run a script a button is not checked with.")
        facts = {k: v for k, v in self.control.items() if not k.startswith("_")}
        facts.update(self.control.get("_live", {}))
        facts["index"] = arg["index"]  # type: ignore[index]
        return facts

    def click(self, *, timeout: object = None, **kwargs: object) -> None:
        """Only a plain click on a standard button. ``force``, modifiers, positions and the like are refused."""
        self.context.events.touch()
        self.context.raise_if_closed()
        if kwargs or self.control.get("index", -1) < 0 or self.control.get("tag") not in ("button", "input"):
            self.context.forbidden.append("click")
            raise AssertionError("The fake browser only allows a plain click() on a standard button")
        if self.control.get("_click_error"):
            raise self.control["_click_error"]
        if self.control.get("disabled") or self.control.get("visible") is False:
            raise TimeoutError("Element is not enabled or visible")
        self.context.clicked.append((self.frame.page, self.control.get("text") or self.control.get("aria_label", "")))
        self.context.events.append(f"click {self.control.get('text', '')}")
        effect = self.control.get("_on_click")
        if effect:
            effect(self.frame.page)


class FakeNavLocator(_Guarded):
    """The standard buttons of the current canned page: ``count`` and ``nth``. Nothing else."""

    def __init__(self, frame: "FakeFrame") -> None:
        self.frame, self.context = frame, frame.context

    def _buttons(self) -> list[dict]:
        return [c for c in self.frame.current_step_facts()["controls"] if c.get("index", -1) >= 0]

    def count(self) -> int:
        self.context.events.touch()
        self.context.raise_if_closed()
        return len(self._buttons())

    def nth(self, index: int) -> FakeNavTarget:
        self.context.events.touch()
        self.context.raise_if_closed()
        matches = [c for c in self._buttons() if c["index"] == index]
        assert len(matches) == 1, f"no standard button at position {index}"
        return FakeNavTarget(self.frame, matches[0])


class FakeFrame(_Guarded):
    """A frame that answers ``evaluate`` with canned page-script output and records every call.

    ``responses`` is what successive ``evaluate`` calls return (the last one repeats), which
    lets a test simulate a form that renders late.
    """

    def __init__(self, page: "FakePage", url: str | None = None, responses: list[dict] | dict | None = None) -> None:
        self.page, self.context = page, page.context
        self._url = url  # None for the main frame: it follows the page's address
        self.responses: list[dict] = [] if responses is None else (responses if isinstance(responses, list) else [responses])
        self.evaluations: list[tuple[str, object]] = []
        self.evaluate_error: Exception | None = None
        #: What the step-facts script reports: a dict, a callable(frame) -> dict, or None for a page with no buttons.
        self.step_facts: object = None
        self.step_evaluations: list[object] = []  # the options every step-facts run was given
        self.values: dict[tuple, str] = {}  # what has been typed into each control
        self.selected: dict[tuple, int] = {}  # the option position chosen in each dropdown
        self.checked: dict[tuple, str | None] = {}  # the value of the radio button checked in each group
        self.ticked: set[tuple] = set()  # the checkboxes that have been ticked: (control id or name, choice value)
        self.popups: dict[str, dict] = {}  # per custom dropdown id: {"open", "selected" (option id), "opened_at"}
        self.polls = 0  # how many times a test page was waited on (``wait_for_timeout``): options may load after some polls
        self.files: dict[tuple, list[tuple[str, int]]] = {}  # (name, size) of the files given to each file input
        self.page_errors = 0  # how many error messages the page shows inside its forms

    def current_controls(self) -> list[dict]:
        index = min(len(self.evaluations) - 1, len(self.responses) - 1)
        return self.responses[max(index, 0)]["elements"] if self.responses else []

    def current_step_facts(self) -> dict:
        facts = self.step_facts(self) if callable(self.step_facts) else self.step_facts
        return copy.deepcopy(facts) if facts is not None else default_step_facts(self)

    def wait_for_timeout(self, milliseconds: int) -> None:
        """A bounded wait: it only counts a poll, so a page's options can "arrive" after a number of them."""
        self.context.events.touch()
        self.context.raise_if_closed()
        self.polls += 1

    def _option_control(self, selector: str) -> dict | None:
        """A custom dropdown's option as a control, found by its own id (the only way options are ever looked up)."""
        match = re.fullmatch(r'\[id="((?:[^"\\]|\\.)*)"\]', selector)
        if not match:
            return None
        wanted = re.sub(r"\\(.)", r"\1", match.group(1))
        for owner in self.current_controls():
            for option in (owner.get("_popup") or {}).get("options", []):
                if option.get("id") == wanted:
                    return {"tag": "div", "role": "option", "id": wanted, "_option_of": owner.get("id"), "_option": option}
        return None

    def locator(self, selector: str) -> "FakeLocator | FakeNavLocator":
        """The controls of the current canned page that ``selector`` matches.

        The fake only understands what autofill builds: an optional tag followed by attribute
        clauses on ``id``, ``name``, ``type`` and ``value`` (a radio button's ``choice_value``).
        """
        if selector == NAV_CANDIDATE_SELECTOR:
            return FakeNavLocator(self)
        clause = r'\[(?:id|name|type|value)="(?:[^"\\]|\\.)*"\]'
        whole = re.fullmatch(rf"(?:(\w+))?((?:{clause})+)", selector)
        assert whole, f"the fake only understands id/name/type/value attribute selectors, not {selector!r}"
        tag, clauses = whole.groups()
        wanted = [
            (attribute, re.sub(r"\\(.)", r"\1", raw))
            for attribute, raw in re.findall(r'\[(id|name|type|value)="((?:[^"\\]|\\.)*)"\]', clauses)
        ]
        keys = {"id": "id", "name": "name", "type": "type", "value": "choice_value"}

        def matches(element: dict) -> bool:
            if tag is not None and element.get("tag") != tag:
                return False
            return all(
                str(element.get(keys[a], "")).lower() == v.lower() if a == "type" else element.get(keys[a]) == v
                for a, v in wanted
            )

        found = [e for e in self.current_controls() if matches(e)]
        if not found and (option := self._option_control(selector)) is not None:
            found = [option]
        return FakeLocator(self, selector, found)

    @property
    def url(self) -> str:
        return self.page.url if self._url is None else self._url

    def evaluate(self, script: str, arg: object = None) -> dict:
        self.context.events.touch()
        self.context.raise_if_closed()
        if script == PAGE_ERRORS_JS:  # the readiness check's read-only count: kept apart so it never moves ``responses``
            self.context.validation_reads.append("page errors")
            return {"count": self.page_errors}
        if script == STEP_FACTS_JS:  # the workflow's read-only facts: kept apart from the form collector's runs
            self.step_evaluations.append(arg)
            if self.evaluate_error:
                raise self.evaluate_error
            return self.current_step_facts()
        self.evaluations.append((script, arg))
        self.context.evaluations.append(self)
        if self.evaluate_error:
            raise self.evaluate_error
        index = min(len(self.evaluations) - 1, len(self.responses) - 1)
        return copy.deepcopy(self.responses[index]) if index >= 0 else copy.deepcopy(EMPTY_PAGE)


class FakePage(_Guarded):
    def __init__(self, context: "FakeContext") -> None:
        self.context = context
        self.url = "about:blank"
        self.visited: list[str] = []
        self.goto_kwargs: list[dict] = []
        self.brought_to_front = 0
        self.title_text = ""
        self.closed_tab = False
        self.load_state_error: Exception | None = None
        self.waits: list[int] = []
        self.main_frame = FakeFrame(self)
        self.child_frames: list[FakeFrame] = []

    @property
    def frames(self) -> list[FakeFrame]:
        return [self.main_frame, *self.child_frames]

    def goto(self, url: str, **kwargs: object) -> None:
        self.context.events.touch()
        self.context.raise_if_closed()
        if self.context.goto_error:
            raise self.context.goto_error
        self.visited.append(url)
        self.goto_kwargs.append(kwargs)
        self.url = url
        self.context.events.append(f"goto {url}")
        site = self.context.sites.get(url)
        if site:  # what the "website" at this address contains
            self.title_text = site.get("title", "")
            self.main_frame.responses = site["main"] if isinstance(site["main"], list) else [site["main"]]
            self.main_frame.evaluations.clear()
            self.main_frame.step_facts = site.get("facts")
            self.child_frames = [FakeFrame(self, frame_url, payload) for frame_url, payload in site.get("frames", [])]

    def bring_to_front(self) -> None:
        self.context.events.touch()
        self.context.raise_if_closed()
        self.brought_to_front += 1

    def is_closed(self) -> bool:
        return self.closed_tab or self.context.closed

    def close_tab(self) -> None:
        """The user closes just this tab."""
        self.closed_tab = True

    def title(self) -> str:
        self.context.events.touch()
        self.context.raise_if_closed()
        return self.title_text

    def wait_for_load_state(self, state: str = "load", **kwargs: object) -> None:
        self.context.events.touch()
        self.context.raise_if_closed()
        if self.load_state_error:
            raise self.load_state_error

    def wait_for_timeout(self, milliseconds: int) -> None:
        self.context.events.touch()
        self.context.raise_if_closed()
        self.waits.append(milliseconds)


class FakeContext:
    def __init__(self, events: Trace, with_page: bool = True, goto_error: Exception | None = None,
                 wait_error: Exception | None = None, close_error: Exception | None = None) -> None:  # fmt: skip
        self.events, self.goto_error, self.wait_error, self.close_error = events, goto_error, wait_error, close_error
        self.closed = False
        self.pages = [FakePage(self)] if with_page else []
        self.waited: list[tuple[str, float]] = []
        #: What "websites" contain, by address: {"title", "main": payload or [payloads], "frames": [(url, payload)]}.
        self.sites: dict[str, dict] = {}
        self.forbidden: list[str] = []  # calls the fakes refused (see _Guarded)
        self.evaluations: list[FakeFrame] = []  # every frame the page script ran in, in order
        self.filled: list[tuple[str, str, str]] = []  # (frame address, selector, text) of every fill
        self.filled_pages: list["FakePage"] = []  # the tab each fill happened in
        self.live_checks: list[str] = []  # selectors the autofill live check ran on
        self.selected: list[tuple[str, str, str]] = []  # (frame address, selector, value) of every dropdown choice
        self.checked: list[tuple[str, str]] = []  # (frame address, selector) of every radio button checked
        self.uploaded: list[tuple[str, str, str, int, str]] = []  # (frame address, selector, name, size, sha256) of every upload
        self.clicked: list[tuple["FakePage", str]] = []  # (tab, button text) of every button click
        self.validation_reads: list[str] = []  # selectors the read-only readiness check looked at
        self.dropdown_clicks: list[str] = []  # selectors of every custom dropdown / option click autofill made

    def raise_if_closed(self) -> None:
        if self.closed:
            raise RuntimeError(CLOSED_MESSAGE)

    def simulate_user_closing_the_window(self) -> None:
        """The browser disappears without the program asking: later calls raise."""
        self.closed = True

    def new_page(self) -> FakePage:
        self.events.touch()
        self.raise_if_closed()
        page = FakePage(self)
        self.pages.append(page)
        self.events.append("new_page")
        return page

    def cookies(self) -> list:
        self.events.touch()
        self.raise_if_closed()
        return []

    def wait_for_event(self, name: str, timeout: float = 30000) -> None:
        self.waited.append((name, timeout))
        if self.wait_error:
            raise self.wait_error

    def close(self) -> None:
        self.events.append("context.close")
        self.closed = True
        if self.close_error:
            raise self.close_error


class FakeChromium:
    def __init__(self, owner: "FakePlaywright") -> None:
        self.owner = owner

    def launch_persistent_context(self, **kwargs: object) -> FakeContext:
        self.owner.launches.append(kwargs)
        self.owner.events.append("launch")
        if self.owner.launch_error:
            raise self.owner.launch_error
        return self.owner.context


class FakePlaywright:
    def __init__(self, events: Trace, **context_options: object) -> None:
        self.events = events
        self.launches: list[dict] = []
        self.launch_error: Exception | None = None
        self.context = FakeContext(events, **context_options)  # type: ignore[arg-type]
        self.chromium = FakeChromium(self)

    def stop(self) -> None:
        self.events.append("playwright.stop")


class Rig:
    """A session wired to a fake Playwright, with an ordered event log.

    By default every start hands back the same fake Playwright. With
    ``fresh_each_start`` each start gets a new one (as a real restart would), kept in
    ``playwrights``; ``playwright`` is always the latest.
    """

    def __init__(self, profile: Path, *, fresh_each_start: bool = False, **context_options: object) -> None:
        self.events = Trace()
        self.context_options = context_options
        self.fresh_each_start = fresh_each_start
        self.playwright = FakePlaywright(self.events, **context_options)
        self.playwrights = [self.playwright]
        self.starts = 0
        self.settings = BrowserSettings(profile_dir=profile)

    def starter(self) -> FakePlaywright:
        self.starts += 1
        self.events.append("start")
        if self.fresh_each_start and self.starts > 1:
            self.playwright = FakePlaywright(self.events, **self.context_options)
            self.playwrights.append(self.playwright)
        return self.playwright

    def session(self, settings: BrowserSettings | None = None) -> BrowserSession:
        return BrowserSession(settings or self.settings, starter=self.starter)
