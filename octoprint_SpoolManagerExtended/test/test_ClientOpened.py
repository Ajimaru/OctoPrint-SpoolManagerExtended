"""What a browser gets from the plugin when it connects."""

import logging
from types import SimpleNamespace
from unittest import mock

import pytest

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.DatabaseManager import DatabaseManager
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel


@pytest.fixture
def plugin(tmp_path):
    """The plugin with a local database, `messages` are what the browser gets."""
    plugin = SpoolmanagerPlugin.__new__(SpoolmanagerPlugin)
    plugin._logger = logging.getLogger("test.clientOpened")
    plugin._identifier = "SpoolManagerExtended"
    plugin.messages = []
    plugin._plugin_manager = SimpleNamespace(
        send_plugin_message=lambda identifier, data: plugin.messages.append(data)
    )
    plugin._settings = mock.Mock()
    plugin._filamentManagerPluginImplementation = None
    plugin.checkRemainingFilament = mock.Mock()
    plugin.loadSelectedSpools = lambda: [None, SpoolModel(displayName="Red")]
    for name in (
        "_isLegacyMigrationAvailable",
        "_isLegacyMigrationDone",
        "_isLegacyMigrationUndoAvailable",
        "_hasLegacySettings",
    ):
        setattr(plugin, name, mock.Mock(return_value=False))

    settings = DatabaseManager.DatabaseSettings()
    settings.useExternal = False
    settings.baseFolder = str(tmp_path)
    plugin._databaseManager = DatabaseManager(plugin._logger, False)
    plugin._databaseManager.initDatabase(settings, plugin._sendMessageToClient)
    yield plugin
    plugin._databaseManager.closeDatabase()


def test_the_browser_gets_the_selected_spools(plugin):
    plugin._on_clientOpened({})

    (initialData,) = plugin.messages
    assert initialData["action"] == "initialData"
    assert initialData["pluginNotWorking"] is False
    empty, red = initialData["selectedSpools"]
    assert empty is None
    assert red["displayName"] == "Red"


def test_the_data_is_sent_without_waiting(plugin, monkeypatch):
    # events are handled one after the other, waiting here holds up every other plugin
    monkeypatch.setattr("time.sleep", mock.Mock(side_effect=AssertionError("waits")))

    plugin._on_clientOpened({})

    assert [data["action"] for data in plugin.messages] == ["initialData"]


def test_an_unreachable_database_is_reported_once(plugin, tmp_path):
    settings = DatabaseManager.DatabaseSettings()
    settings.useExternal = False
    settings.baseFolder = str(tmp_path / "missing")
    plugin._databaseManager.initDatabase(settings, plugin._sendMessageToClient)

    plugin._on_clientOpened({})

    popup, initialData = plugin.messages
    assert popup["action"] == "showPopUp"
    assert (popup["type"], popup["title"]) == ("error", "connection problem")
    assert popup["message"]
    assert initialData["action"] == "initialData"
    assert initialData["pluginNotWorking"] is True
    assert initialData["selectedSpools"] == []
