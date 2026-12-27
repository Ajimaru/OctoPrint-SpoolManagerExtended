"""Tests for the "Export / Import" tab in the settings dialog."""

import re
from pathlib import Path

import jinja2
import pytest

import octoprint_SpoolManagerExtended as plugin_module

TEMPLATE = "SpoolManager_settings.jinja2"
COLUMNS = [
    {"label": "Spool Name", "mandatory": True, "description": ""},
    {"label": "Note", "mandatory": False, "description": "plain text"},
]


@pytest.fixture(scope="module")
def html():
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(Path(plugin_module.__file__).parent / "templates"),
        autoescape=True,
    )
    return env.get_template(TEMPLATE).render(
        _=lambda text: text,
        url_for=lambda endpoint, **values: (
            "/K9/" + endpoint + str(sorted(values.items()))
        ),
        plugin_SpoolManagerExtended_csvColumns=COLUMNS,
    )


@pytest.fixture(scope="module")
def tab(html):
    start = html.index('id="spmx-tab-spool-Export-Import"')
    return html[start : html.index('id="spmx-tab-spool-Storage"', start)]


def test_the_sections_have_the_order_of_the_other_plugins(tab):
    assert re.findall(r"<h5[^>]*>(.*?)</h5>", tab) == [
        "Export",
        "Import",
        "CSV Import",
        "Database File Restore (.db)",
        "SQL Dump Import (.sql)",
        "CSV format",
    ]


@pytest.mark.parametrize(
    "name, accept, shown",
    [
        ("csv", ".csv", "canImport"),
        ("database", ".db", "hasDatabaseFile"),
        ("dump", ".sql", "hasDump"),
    ],
)
def test_each_import_has_both_modes(tab, name, accept, shown):
    section = next(
        part
        for part in tab.split('class="spoolmanager_transfer"')[1:]
        if f"with: transfer.{name}" in part
    )

    assert f"visible: transfer.{shown}" in section
    assert re.findall(r'value="(\w+)"', section) == ["append", "replace"]
    assert f'accept="{accept}"' in section


def test_the_columns_come_from_the_code(tab):
    mandatory, other = tab.split("Mandatory columns:")[1].split("Other columns:")

    assert "<code>Spool Name</code>" in mandatory
    assert "<code>Note</code>" in other
    assert "plain text" in other


def test_the_csv_result_is_no_html():
    # The messages quote texts of the uploaded file.
    folder = Path(plugin_module.__file__).parent / "templates"
    dialog = (folder / "SpoolManager_dialog_csvImportStatus.jinja2").read_text("utf-8")

    assert "html:" not in dialog
    assert "white-space: pre-line" in dialog
