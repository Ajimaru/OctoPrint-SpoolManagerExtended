"""Tests for the "Storage" tab in the settings dialog."""

import logging
import re
import sqlite3
from pathlib import Path

import octoprint_SpoolManagerExtended as plugin_module
from octoprint_SpoolManagerExtended.DatabaseManager import DatabaseManager

PACKAGE_DIR = Path(plugin_module.__file__).parent
TEMPLATE = PACKAGE_DIR / "templates" / "SpoolManager_settings.jinja2"


def read_storage_tab():
    html = TEMPLATE.read_text(encoding="utf-8")
    start = html.index('id="spmx-tab-spool-Storage"')
    return html[start : html.index('id="spmx-tab-spool-MQTT"', start)]


def read_buttons(label):
    """The markup of the tab's buttons with this label."""
    parts = read_storage_tab().split("<button")[1:]
    buttons = [part.split("</button>")[0] for part in parts]
    return [button for button in buttons if f'{{{{ _("{label}") }}}}' in button]


def test_each_database_is_selected_in_its_own_section():
    tab = read_storage_tab()

    positions = [
        tab.index(text)
        for text in (
            '{{ _("Local SQLite3 Database") }}',
            "checkedValue: false",
            '{{ _("Use local SQLite3 database") }}',
            '{{ _("External Database") }}',
            "checkedValue: true",
            '{{ _("Use external database") }}',
            '{{ _("When using an external database, you will be responsible',
            '{{ _("Database scheme") }}',
        )
    ]
    assert positions == sorted(positions)


def test_the_connection_tests_have_a_plug_that_turns_while_testing():
    buttons = read_buttons("Test Connection")

    assert len(buttons) == 2
    for button in buttons:
        assert 'class="fas fa-plug"' in button
        assert "css: {'fa-spin': databaseTestInProgress}" in button


def test_copying_has_an_icon_and_needs_a_tested_connection():
    (button,) = read_buttons("Copy Spools from Internal DB")

    assert 'class="fas fa-copy"' in button
    assert "enable: showExternalSuccessMessage() && !databaseBusy()" in button


def test_the_buttons_wait_for_a_running_request():
    parts = read_storage_tab().split("<button")[1:]
    deletes = [part for part in parts if "deleteDatabaseAction(" in part]

    assert len(deletes) == 2
    for button in deletes + read_buttons("Test Connection"):
        assert "disable: databaseBusy" in button.split("</button>")[0]


def test_the_backup_example_is_named_like_a_real_backup(tmp_path):
    manager = DatabaseManager(logging.getLogger(__name__), False)
    settings = manager.DatabaseSettings()
    settings.fileLocation = str(tmp_path / "spoolmanager.db")
    sqlite3.connect(settings.fileLocation).close()
    backup = Path(manager.backupDatabaseFile(settings))

    example = read_storage_tab().split("<code>")[1].split("</code>")[0]
    # Same name but for the scheme version and the time.
    pattern = re.compile(r"V[^-]+-\d{8}-\d{4}")
    assert pattern.sub("*", example) == pattern.sub("*", backup.name)
