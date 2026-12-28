"""Suggestions for the material variant in the dialogs."""

import re
from pathlib import Path

import pytest

import octoprint_SpoolManagerExtended as plugin_module

TEMPLATES = Path(plugin_module.__file__).parent / "templates"
LIST_ID = "spmx-material-characteristics"


def read(name):
    return (TEMPLATES / f"{name}.jinja2").read_text(encoding="utf-8")


def test_common_variants_are_suggested():
    html = read("SpoolManager_tab_dialogs")
    (suggestions,) = re.findall(rf'<datalist id="{LIST_ID}">(.*?)</datalist>', html, re.S)

    values = re.findall(r'<option value="([^"]+)">', suggestions)

    assert {"Basic", "Matte", "Silk", "High Speed"} <= set(values)
    assert len(values) == len(set(values))


@pytest.mark.parametrize(
    "template", ["SpoolManager_dialog_editSpool", "SpoolManager_dialog_addSpoolWizard"]
)
def test_the_variant_stays_a_text_field_with_suggestions(template):
    # a tag brings names of its own, such as "Silk Matte" or "SnapSpeed"
    (field,) = re.findall(
        r"<input\b[^>]*materialCharacteristic[^>]*>", read(template), re.S
    )

    assert 'type="text"' in field
    assert f'list="{LIST_ID}"' in field
