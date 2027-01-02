"""Tests for the selected spools while the database cannot be reached.

"Not in the database" and "the database does not answer" looked the same: selecting a
spool again during an outage took it out of its tool, and the filament of the running
print had no spool to go to. A start during an outage reported every tool as empty.
"""

import contextlib
import datetime
import inspect
import logging
import os
import tempfile
import unittest
from unittest import mock

import flask
import peewee
from werkzeug.exceptions import ServiceUnavailable

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.api import Transformer
from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.DatabaseManager import MODELS, DatabaseManager
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel


class _Settings:
    def __init__(self, selectedSpools):
        self.selectedSpools = selectedSpools

    def get(self, keys):
        assert keys == [SettingsKeys.SETTINGS_KEY_SELECTED_SPOOLS_DATABASE_IDS]
        return self.selectedSpools

    def set(self, keys, value):
        self.selectedSpools = value

    def save(self):
        pass


class _Api(SpoolManagerAPI):
    # The routes only; SpoolManagerAPI.__init__ is deliberately not called.
    def __init__(self, databaseManager, selectedSpools):
        self._logger = logging.getLogger("test.unreadableSpools")
        self._databaseManager = databaseManager
        self._settings = _Settings(selectedSpools)
        self._printer = mock.Mock()
        self._printer.is_printing.return_value = True
        self.commitOdometerData = mock.Mock()
        self.checkRemainingFilament = mock.Mock()
        self.update_temp_offsets = mock.Mock()
        self._announceSpoolSelectionChange = mock.Mock()
        self._sendMessageToClient = mock.Mock()

    def select(self, toolIndex, databaseId):
        app = flask.Flask(__name__)
        selection = {
            "databaseId": databaseId,
            "toolIndex": toolIndex,
            "commitCurrentSpoolValues": True,
        }
        with app.test_request_context("/", method="PUT", json=selection):
            route = inspect.unwrap(SpoolManagerAPI.select_spool)
            return app.make_response(route(self)).get_json()


class _DatabaseTestCase(unittest.TestCase):
    def setUp(self):
        for model in MODELS:
            self.addCleanup(model.bind, model._meta.database)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.manager = DatabaseManager(logging.getLogger("test.unreadableSpools"), False)
        self.manager.initDatabase(self._settingsFor(folder.name), lambda *args: None)
        self.folder = folder.name
        self.databaseId = self.manager.saveSpool(SpoolModel(displayName="Red PLA"))

    @staticmethod
    def _settingsFor(folder):
        settings = DatabaseManager.DatabaseSettings()
        settings.baseFolder = folder
        settings.fileLocation = DatabaseManager.buildDefaultDatabaseFileLocation(folder)
        return settings

    @contextlib.contextmanager
    def _outage(self):
        failure = peewee.OperationalError("unable to open database file")
        with mock.patch.object(peewee.SqliteDatabase, "_connect", side_effect=failure):
            yield


class TestLastKnownSpool(_DatabaseTestCase):
    def test_aSpoolIsKnownFromTheLastTimeItWasRead(self):
        self.manager.loadSpool(self.databaseId)

        with self._outage():
            self.assertIsNone(self.manager.loadSpool(self.databaseId))

        spool = self.manager.lastKnownSpool(self.databaseId)
        self.assertEqual(spool.displayName, "Red PLA")

    def test_whatIsDoneWithALoadedSpoolDoesNotChangeIt(self):
        loadedSpool = self.manager.loadSpool(self.databaseId)
        loadedSpool.displayName = "Not saved"
        # what the browser gets has texts in place of the dates and numbers
        Transformer.transformSpoolModelToDict(loadedSpool)

        spool = self.manager.lastKnownSpool(self.databaseId)
        self.assertEqual(spool.displayName, "Red PLA")
        self.assertIsInstance(spool.created, datetime.datetime)

    def test_aSavedChangeIsKnown(self):
        spool = self.manager.loadSpool(self.databaseId)
        spool.displayName = "Blue PLA"
        self.manager.saveSpool(spool)

        spool = self.manager.lastKnownSpool(self.databaseId)
        self.assertEqual(spool.displayName, "Blue PLA")

    def test_ofASpoolNeverReadOnlyTheIdIsKnown(self):
        spool = self.manager.lastKnownSpool(self.databaseId)

        self.assertEqual(spool.databaseId, self.databaseId)
        self.assertIsNone(spool.displayName)
        self.assertIsNone(spool.created)

    def test_aDeletedSpoolIsKnownToBeGone(self):
        self.manager.loadSpool(self.databaseId)
        self.manager.deleteSpool(self.databaseId)
        self.assertIsNone(self.manager.loadSpool(self.databaseId))

        self.assertIsNone(self.manager.lastKnownSpool(self.databaseId))

    def test_theSpoolsOfAnotherDatabaseAreNotMixedUp(self):
        self.manager.loadSpool(self.databaseId)
        other = os.path.join(self.folder, "other")
        os.mkdir(other)
        self.manager.assignNewDatabaseSettings(self._settingsFor(other))

        with self._outage():
            self.manager.loadSpool(self.databaseId)

        self.assertIsNone(self.manager.lastKnownSpool(self.databaseId).displayName)


class TestSelection(_DatabaseTestCase):
    def test_aSpoolThatCannotBeReadStaysInItsTool(self):
        api = _Api(self.manager, [None, self.databaseId])

        with self._outage(), self.assertRaises(ServiceUnavailable):
            api.select(1, self.databaseId)

        self.assertEqual(api._settings.selectedSpools, [None, self.databaseId])
        # nothing was changed, so nothing had to be booked before the change
        api.commitOdometerData.assert_not_called()

    def test_theDatabaseMayGetLostAfterTheFirstLook(self):
        # the spool is read again once the filament used so far is booked
        api = _Api(self.manager, [None, self.databaseId])
        outage = contextlib.ExitStack()
        api.commitOdometerData.side_effect = lambda: outage.enter_context(self._outage())

        with outage, self.assertRaises(ServiceUnavailable):
            api.select(1, self.databaseId)

        api.commitOdometerData.assert_called_once_with()
        self.assertEqual(api._settings.selectedSpools, [None, self.databaseId])
        api._announceSpoolSelectionChange.assert_not_called()
        api.update_temp_offsets.assert_not_called()

    def test_aScannedSpoolStaysInItsToolAsWell(self):
        # by its QR code or RFID tag
        api = _Api(self.manager, [self.databaseId])
        api._printer.is_printing.return_value = False
        outage = contextlib.ExitStack()

        def loseTheDatabase():
            outage.enter_context(self._outage())
            return {"extruder": {"count": 1}}

        api._printer_profile_manager = mock.Mock(get_current_or_default=loseTheDatabase)

        with outage:
            answer = api.selectSpoolForTool(0, self.databaseId)

        self.assertNotEqual(answer["status"], "selected")
        self.assertEqual(api._settings.selectedSpools, [self.databaseId])

    def test_aToolIsClearedWithoutTheDatabase(self):
        api = _Api(self.manager, [None, self.databaseId])

        with self._outage():
            answer = api.select(1, -1)

        self.assertEqual(answer, {"selectedSpool": None})
        self.assertEqual(api._settings.selectedSpools, [None, None])

    def test_aDeletedSpoolIsTakenOutOfItsTool(self):
        self.manager.deleteSpool(self.databaseId)
        api = _Api(self.manager, [None, self.databaseId])

        self.assertEqual(api.select(1, self.databaseId), {"selectedSpool": None})

        self.assertEqual(api._settings.selectedSpools, [None, None])

    def test_onlyASpoolThatIsGoneIsCalledDeleted(self):
        api = _Api(self.manager, [self.databaseId])

        with self._outage(), self.assertLogs(api._logger, "WARNING") as unreachable:
            self.assertEqual(api.loadSelectedSpools(), [None])
        self.manager.deleteSpool(self.databaseId)
        with self.assertLogs(api._logger, "WARNING") as deleted:
            self.assertEqual(api.loadSelectedSpools(), [None])

        self.assertNotIn("deleted", "".join(self._messagesOf(api, unreachable)))
        self.assertIn("deleted", "".join(self._messagesOf(api, deleted)))

    @staticmethod
    def _messagesOf(api, logged):
        return [r.getMessage() for r in logged.records if r.name == api._logger.name]


class TestStart(_DatabaseTestCase):
    def _start(self, *selectedSpools):
        # Starts the plugin; returns the events it fires as (name, tool).
        plugin = SpoolmanagerPlugin.__new__(SpoolmanagerPlugin)
        plugin._logger = logging.getLogger("test.unreadableSpools")
        plugin._identifier = "SpoolManagerExtended"
        plugin._databaseManager = self.manager
        plugin._settings = _Settings(list(selectedSpools))
        plugin._lastAnnouncedSpoolIds = {}
        plugin._event_bus = mock.Mock()
        plugin._mqttManager = mock.Mock()
        plugin._pendingUsage = mock.Mock()
        plugin._u1RfidManager = mock.Mock()
        plugin._checkForMissingPluginInfos = mock.Mock()
        plugin._scheduleOctoScaleFirmwareProbe = mock.Mock()
        plugin.on_after_startup()
        prefix = "plugin_spoolmanagerextended_spool_"
        return [
            (call.args[0].removeprefix(prefix), call.kwargs["payload"]["toolId"])
            for call in plugin._event_bus.fire.call_args_list
        ]

    def test_theStateOfEveryToolIsReported(self):
        self.assertEqual(
            self._start(self.databaseId, None), [("selected", 0), ("deselected", 1)]
        )

    def test_aSpoolThatCannotBeReadIsNotReportedAsDeselected(self):
        with self._outage():
            events = self._start(self.databaseId, None)

        self.assertEqual(events, [("deselected", 1)])


if __name__ == "__main__":
    unittest.main()
