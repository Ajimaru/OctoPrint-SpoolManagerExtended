"""Buttons in the forms of the plugin."""

import re
from pathlib import Path

import pytest

import octoprint_SpoolManagerExtended as plugin_module

TEMPLATES = sorted((Path(plugin_module.__file__).parent / "templates").glob("*.jinja2"))


def read_form_buttons(template):
    """The opening tags of the buttons within forms."""
    html = template.read_text(encoding="utf-8")
    html = re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)
    forms = re.findall(r"<form\b.*?</form>", html, re.DOTALL)
    return [tag for form in forms for tag in re.findall(r"<button\b[^>]*>", form)]


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda path: path.stem)
def test_every_button_of_a_form_has_a_type(template):
    # Without one, Enter in a text field clicks the first of them, even a hidden one.
    untyped = [tag for tag in read_form_buttons(template) if " type=" not in tag]

    assert untyped == []


def test_the_forms_with_buttons_are_found():
    assert {path.stem for path in TEMPLATES if read_form_buttons(path)} == {
        "SpoolManager_dialog_addSpoolWizard",
        "SpoolManager_dialog_editSpool",
        "SpoolManager_settings",
    }
