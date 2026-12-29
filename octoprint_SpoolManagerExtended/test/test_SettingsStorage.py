"""Tests for the "Storage" tab in the settings dialog."""

import logging
import re
import sqlite3
from pathlib import Path

import octoprint_SpoolManagerExtended as plugin_module
from octoprint_SpoolManagerExtended.DatabaseManager import DatabaseManager

PACKAGE_DIR = Path(plugin_module.__file__).parent
TEMPLATE = PACKAGE_DIR / "templates" / "SpoolManager_settings.jinja2"
SCRIPT = PACKAGE_DIR / "static" / "js" / "SpoolManager.js"


def read_storage_tab():
    html = TEMPLATE.read_text(encoding="utf-8")
    start = html.index('id="spmx-tab-spool-Storage"')
    return html[start : html.index('id="spmx-tab-spool-MQTT"', start)]


def read_buttons(label):
    """The markup of the tab's buttons with this label."""
    parts = read_storage_tab().split("<button")[1:]
    buttons = [part.split("</button>")[0] for part in parts]
    return [button for button in buttons if f'{{{{ _("{label}") }}}}' in button]


def test_default_database_type_can_be_selected():
    """Otherwise the browser picks another one and the first save stores that."""
    plugin = plugin_module.SpoolmanagerPlugin()
    plugin._plugin_version = "2.0.0"
    plugin.get_plugin_data_folder = lambda: "/tmp"
    select = read_storage_tab().split('data-bind="value: pluginSettings.databaseType">')
    options = re.findall(r'<option value="([^"]+)"', select[1].split("</select>")[0])

    assert plugin.get_settings_defaults()["databaseType"] in options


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
    assert (
        "enable: showExternalSuccessMessage() && !copyProblem() && !databaseBusy()"
    ) in button


def test_the_tab_says_why_the_local_spools_cannot_be_copied():
    # Between the buttons of the external database and the next section.
    tab = read_storage_tab()
    row = tab.index("click: copySpools")
    hint = tab.index('<div class="control-group" data-bind="visible: copyProblem">')

    assert row < hint < tab.index('{{ _("Database scheme") }}')
    assert 'class="help-block" data-bind="text: copyProblem"' in tab[hint:]


def test_the_row_ends_with_a_dump_of_the_external_database_in_use():
    parts = read_storage_tab().split("<button")[1:]
    row = parts[parts.index(next(p for p in parts if "click: copySpools" in p)) + 1]
    button = row.split("</button>")[0]

    # It only shows an icon.
    assert "title=\"{{ _('Download SQL dump') }}\"" in button
    assert 'class="icon-download"' in button
    # The server dumps the database in use, and only MySQL / MariaDB.
    assert "visible: isExternalMySQL() && isSelectedDatabaseInUse()" in button
    assert "disable: databaseBusy" in button


def test_a_dump_drops_the_last_success_but_copying_stays_possible():
    script = SCRIPT.read_text(encoding="utf-8")
    action = script.split("self.downloadDatabaseDumpAction = ")[1].split("};")[0]

    # Whether the connection was tested also decides on copying, so only the text goes.
    assert 'self.databaseSuccessMessage("");' in action
    assert "showExternalSuccessMessage" not in action
    assert "visible: showExternalSuccessMessage() && databaseSuccessMessage()" in (
        read_storage_tab()
    )


def test_the_settings_name_the_database_server_like_the_type_to_choose():
    html = TEMPLATE.read_text(encoding="utf-8")

    assert '<option value="mysql">MySQL / MariaDB</option>' in html
    texts = re.findall(r'_\("([^"]*)"\)', html)
    assert [t for t in texts if "MySQL" in t.replace("MySQL / MariaDB", "")] == []


def test_the_buttons_wait_for_a_running_request():
    parts = read_storage_tab().split("<button")[1:]
    deletes = [part for part in parts if "deleteDatabaseAction(" in part]

    assert len(deletes) == 2
    for button in deletes + read_buttons("Test Connection"):
        assert "disable: databaseBusy" in button.split("</button>")[0]


def test_the_delete_buttons_say_what_they_delete():
    # They only show an icon.
    parts = read_storage_tab().split("<button")[1:]
    titles = {
        databaseType: part.split("title=\"{{ _('")[1].split("')")[0]
        for part in parts
        for databaseType in ("internal", "external")
        if f"deleteDatabaseAction('{databaseType}')" in part
    }

    assert titles == {
        "internal": "Delete all spools in the local database",
        "external": "Delete all spools in the external database",
    }


def test_a_success_names_what_was_done():
    # A fixed text said "Database connection successful" after copying and deleting too.
    parts = read_storage_tab().split('data-bind="visible: show')[1:]
    boxes = [part for part in parts if "SuccessMessage" in part.partition('"')[0]]

    assert len(boxes) == 2
    for box in boxes:
        assert 'data-bind="text: databaseSuccessMessage"' in box.split("<h5")[0]


def read_file_help():
    """The "?" text at the location of the local database file."""
    label = '{{ _("Database file location") }}{{ help(_("'
    return read_storage_tab().split(label)[1].split('")) }}')[0]


def test_the_backup_example_is_named_like_a_real_backup(tmp_path):
    manager = DatabaseManager(logging.getLogger(__name__), False)
    settings = manager.DatabaseSettings()
    settings.fileLocation = str(tmp_path / "spoolmanager.db")
    sqlite3.connect(settings.fileLocation).close()
    backup = Path(manager.backupDatabaseFile(settings))

    text = read_file_help()
    assert text.startswith("Before a scheme upgrade and before an import")
    example = text.split()[-1]
    # Same name but for the scheme version and the time.
    pattern = re.compile(r"V[^-]+-\d{8}-\d{4}")
    assert pattern.sub("*", example) == pattern.sub("*", backup.name)
    assert "Backupname" not in read_storage_tab()


def test_a_failed_migration_is_reported_next_to_its_buttons():
    # The settings are migrated in the tab General, the database in Storage.
    html = TEMPLATE.read_text(encoding="utf-8")
    storage = html.index('id="spmx-tab-spool-Storage"')
    general = html.index('id="spmx-tab-spool-General"')
    next_tab = html.index('class="tab-pane"', general)

    settings_error = html.index('data-bind="text: legacySettingsErrorText"')
    database_error = html.index('data-bind="text: legacyDatabaseErrorText"')

    assert html.index("click: undoLegacySettingsAction") < settings_error < next_tab
    assert html.index("click: undoLegacyDatabaseAction") < database_error
    assert storage < database_error < html.index('id="spmx-tab-spool-MQTT"', storage)
