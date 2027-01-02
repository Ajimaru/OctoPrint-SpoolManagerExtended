"""The temperature offsets in OctoPrint follow the selected spools.

OctoPrint only adds to the offsets it has, so a heater that is left out keeps its value.
"""

import contextlib
import inspect
import logging
import tempfile
import unittest
from unittest import mock

import flask
import octoprint.plugin
import peewee
from octoprint.events import Events

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.api import Transformer
from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.DatabaseManager import MODELS, DatabaseManager
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel

TOOL = SettingsKeys.SETTINGS_KEY_TOOL_OFFSET_ENABLED
BED = SettingsKeys.SETTINGS_KEY_BED_OFFSET_ENABLED
ENCLOSURE = SettingsKeys.SETTINGS_KEY_ENCLOSURE_OFFSET_ENABLED
SELECTED = SettingsKeys.SETTINGS_KEY_SELECTED_SPOOLS_DATABASE_IDS


class _Settings:
    def __init__(self, **values):
        self.values = values

    def get(self, path):
        return self.values.get(path[0])

    def get_boolean(self, path):
        return bool(self.values.get(path[0]))

    def set(self, path, value):
        self.values[path[0]] = value

    def save(self):
        pass


class _OffsetsTestCase(unittest.TestCase):
    """A plugin with two tools, a real database and the offsets OctoPrint keeps."""

    def setUp(self):
        for model in MODELS:
            self.addCleanup(model.bind, model._meta.database)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        databaseSettings = DatabaseManager.DatabaseSettings()
        databaseSettings.baseFolder = folder.name
        databaseSettings.fileLocation = DatabaseManager.buildDefaultDatabaseFileLocation(
            folder.name
        )
        manager = DatabaseManager(logging.getLogger("test.offsets"), False)
        manager.initDatabase(databaseSettings, lambda *args: None)

        self.offsets = {}
        plugin = SpoolmanagerPlugin.__new__(SpoolmanagerPlugin)
        plugin._logger = logging.getLogger("test.offsets")
        plugin._databaseManager = manager
        plugin._settings = _Settings(
            **{SELECTED: [], TOOL: True, BED: True, ENCLOSURE: True}
        )
        plugin._printer = mock.Mock()
        plugin._printer.is_printing.return_value = False
        plugin._printer.set_temperature_offset.side_effect = self.offsets.update
        plugin._printer_profile_manager = mock.Mock()
        plugin._printer_profile_manager.get_current_or_default.return_value = {
            "extruder": {"count": 2}
        }
        plugin._announceSpoolSelectionChange = mock.Mock()
        plugin._sendMessageToClient = mock.Mock()
        plugin._sendDataToClient = mock.Mock()
        plugin._sendPayload2EventBus = mock.Mock()
        plugin.checkRemainingFilament = mock.Mock()
        self.plugin = plugin

        self.hot = self.spool("Hot", tool=10, bed=5, enclosure=2)
        self.plain = self.spool("Plain")

    def spool(self, name, tool=None, bed=None, enclosure=None):
        return self.plugin._databaseManager.saveSpool(
            SpoolModel(
                displayName=name,
                color="#ff0000",
                colorName="red",
                material="PLA",
                vendor="Acme",
                diameter=1.75,
                offsetTemperature=tool,
                offsetBedTemperature=bed,
                offsetEnclosureTemperature=enclosure,
            )
        )

    def call(self, route, *arguments, **request):
        app = flask.Flask(__name__)
        with app.test_request_context("/", **request):
            return app.make_response(inspect.unwrap(route)(self.plugin, *arguments))

    def select(self, toolIndex, databaseId):
        self.call(
            SpoolManagerAPI.select_spool,
            method="PUT",
            json={"databaseId": databaseId, "toolIndex": toolIndex},
        )

    @contextlib.contextmanager
    def outage(self):
        failure = peewee.OperationalError("unable to open database file")
        with mock.patch.object(peewee.SqliteDatabase, "_connect", side_effect=failure):
            yield

    def assertOffsets(self, tool0=0, tool1=0, bed=0, chamber=0):
        self.assertEqual(
            self.offsets, {"tool0": tool0, "tool1": tool1, "bed": bed, "chamber": chamber}
        )


class TestSelectingASpool(_OffsetsTestCase):
    def test_itsOffsetsAreApplied(self):
        self.select(1, self.hot)

        self.assertOffsets(tool1=10, bed=5, chamber=2)

    def test_aSpoolWithoutOffsetsResetsThoseOfTheOneBefore(self):
        self.select(0, self.hot)

        self.select(0, self.plain)

        self.assertOffsets()

    def test_deselectingResetsTheOffsets(self):
        self.select(0, self.hot)

        self.select(0, -1)

        self.assertOffsets()

    def test_aSpoolMovedToAnotherToolTakesItsOffsetAlong(self):
        self.select(0, self.hot)

        self.select(1, self.hot)

        self.assertOffsets(tool1=10, bed=5, chamber=2)

    def test_aSpoolWithoutValueLeavesTheBedToTheOtherTool(self):
        self.select(0, self.hot)

        self.select(1, self.plain)

        self.assertOffsets(tool0=10, bed=5, chamber=2)

    def test_theLastToolWithAValueDecidesForTheBed(self):
        self.select(1, self.spool("Warm", bed=7))

        self.select(0, self.hot)

        self.assertOffsets(tool0=10, bed=7, chamber=2)

    def test_aScannedSpoolCountsAsWell(self):
        # by its QR code or RFID tag
        self.plugin.selectSpoolForTool(0, self.hot)
        self.assertOffsets(tool0=10, bed=5, chamber=2)

        self.plugin.selectSpoolForTool(0, self.plain)
        self.assertOffsets()

    def test_onlyEnabledOffsetsAreTouched(self):
        self.plugin._settings.values.update({TOOL: False, ENCLOSURE: False})

        self.select(0, self.hot)

        self.assertEqual(self.offsets, {"bed": 5})

    def test_withoutEnabledOffsetsNothingIsReadOrSent(self):
        self.plugin._settings.values.update({TOOL: False, BED: False, ENCLOSURE: False})
        self.plugin.loadSelectedSpools = mock.Mock()

        self.plugin.update_temp_offsets()

        self.plugin.loadSelectedSpools.assert_not_called()
        self.plugin._printer.set_temperature_offset.assert_not_called()

    def test_aFailureIsReportedAndTheSpoolIsSelected(self):
        self.plugin._printer.set_temperature_offset.side_effect = ValueError("no")

        with self.assertLogs(self.plugin._logger, "ERROR"):
            self.select(0, self.hot)

        self.assertEqual(self.plugin._settings.get([SELECTED]), [self.hot])
        self.plugin._sendMessageToClient.assert_called_once()


class TestStartingAPrint(_OffsetsTestCase):
    def start(self):
        answer = self.call(SpoolManagerAPI.start_print_confirmed)
        self.assertEqual(answer.get_json(), {"result": "goForIt"})

    def test_theOffsetsOfTheSelectedSpoolsReplaceAllOthers(self):
        self.plugin._settings.values[SELECTED] = [None, self.hot]
        self.offsets.update(tool0=3, bed=1)

        self.start()

        self.assertOffsets(tool1=10, bed=5, chamber=2)

    def test_aToolThePrinterDoesNotHaveIsLeftOut(self):
        # left over from a printer profile with more tools
        self.plugin._settings.values[SELECTED] = [self.plain, None, self.hot]

        self.start()

        self.assertOffsets()

    def test_aLostDatabaseKeepsTheLastKnownOffsets(self):
        self.select(0, self.hot)

        with self.outage():
            self.start()

        self.assertOffsets(tool0=10, bed=5, chamber=2)


class TestSpoolsThatAreGone(_OffsetsTestCase):
    def setUp(self):
        super().setUp()
        self.select(0, self.hot)

    def test_deletingASelectedSpoolResetsItsOffsets(self):
        self.call(SpoolManagerAPI.deleteSpool, self.hot)

        self.assertOffsets()

    def test_deletingAnotherSpoolChangesNothing(self):
        self.offsets["tool0"] = 3  # set by hand

        self.call(SpoolManagerAPI.deleteSpool, self.plain)

        self.assertOffsets(tool0=3, bed=5, chamber=2)

    def test_clearingTheWholeSelectionResetsTheOffsets(self):
        self.plugin._resetSelectedSpools()

        self.assertOffsets()


class TestWhileTheSpoolStaysSelected(_OffsetsTestCase):
    def setUp(self):
        super().setUp()
        self.select(0, self.hot)

    def finishPrint(self, event):
        plugin = self.plugin
        plugin.alreadyCanceled = False
        plugin._printJobStartedTimestamp = None
        plugin._interruptedPrint = mock.Mock(startedAt=None)
        plugin._endedBeforePrinting = mock.Mock(return_value=False)
        plugin._jobEndFilePosition = mock.Mock()
        plugin._jobEndProgress = mock.Mock()
        plugin.commitOdometerData = mock.Mock()
        plugin._evaluateRequiredWeight = mock.Mock(return_value={})
        plugin.on_event(event, {})
        plugin.commitOdometerData.assert_called_once()

    def save(self, databaseId, **changes):
        current = self.plugin._databaseManager.loadSpool(databaseId)
        answer = self.call(
            SpoolManagerAPI.saveSpool,
            method="PUT",
            json={**Transformer.transformSpoolModelToDict(current), **changes},
        )
        self.assertEqual(answer.status_code, 200)

    def test_theOffsetsAreKeptAfterAPrint(self):
        for event in (Events.PRINT_DONE, Events.PRINT_FAILED, Events.PRINT_CANCELLED):
            with self.subTest(event):
                self.finishPrint(event)

                self.assertOffsets(tool0=10, bed=5, chamber=2)

    def test_theyAreAppliedToANewConnection(self):
        self.offsets.clear()  # OctoPrint starts a connection without any

        self.plugin.on_event(Events.CONNECTED, {})

        self.assertOffsets(tool0=10, bed=5, chamber=2)

    def test_aChangedOffsetIsAppliedOnceTheSpoolIsSaved(self):
        self.save(self.hot, offsetTemperature=-5, offsetBedTemperature=None)

        self.assertOffsets(tool0=-5, chamber=2)

    def test_anyOtherChangeLeavesOffsetsSetByHandAlone(self):
        self.select(1, self.plain)
        self.offsets.update(tool0=3, tool1=4)  # set by hand

        # the dialog sends an empty field as an empty text
        self.save(self.hot, noteText="dry it")
        self.save(self.plain, offsetTemperature="", noteText="dry it as well")
        self.save(self.spool("Spare"), offsetTemperature=8)

        self.assertOffsets(tool0=3, tool1=4, bed=5, chamber=2)


class TestChangingTheSettings(_OffsetsTestCase):
    def setUp(self):
        super().setUp()
        self.select(1, self.hot)
        self.plugin._mqttManager = mock.Mock()
        self.plugin._applyDatabaseSettings = mock.Mock()
        self.plugin._normalizeOctoScaleUrl = mock.Mock(return_value="")

    def saveSettings(self, **changes):
        def store(plugin, data):
            plugin._settings.values.update(data)

        settingsPlugin = octoprint.plugin.SettingsPlugin
        with mock.patch.object(settingsPlugin, "on_settings_save", store):
            self.plugin.on_settings_save(changes)

    def test_anOffsetTurnedOffIsResetForEveryTool(self):
        self.saveSettings(**{TOOL: False})
        self.assertOffsets(bed=5, chamber=2)

        self.saveSettings(**{BED: False, ENCLOSURE: False})
        self.assertOffsets()

    def test_anOffsetTurnedOnAppliesAtOnce(self):
        # without a print job being loaded
        self.plugin._settings.values.update({TOOL: False, BED: False, ENCLOSURE: False})
        self.offsets.clear()

        self.saveSettings(**{TOOL: True})

        self.assertEqual(self.offsets, {"tool0": 0, "tool1": 10})

    def test_otherSettingsLeaveOffsetsSetByHandAlone(self):
        self.offsets["tool1"] = 3

        self.saveSettings(someOtherSetting=True)

        self.assertOffsets(tool1=3, bed=5, chamber=2)


if __name__ == "__main__":
    unittest.main()
