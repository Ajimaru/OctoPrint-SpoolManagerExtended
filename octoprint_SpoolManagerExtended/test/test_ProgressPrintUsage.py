# Tests for booking a job that ended early and that nothing could count: a job the
# printer runs by itself (a Bambu printer printing from its own storage) streams nothing
# through OctoPrint, and neither Klipper's count nor an SD file position exists for it.
# The sliced length is booked scaled by the progress the printer reported, source
# "progressEstimated". A finished job keeps booking the sliced plan.
#
# Run with:  .venv/bin/python -m pytest
# octoprint_SpoolManagerExtended/test/test_ProgressPrintUsage.py

import logging
import types
import unittest

import peewee

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.DatabaseManager import MODELS, DatabaseManager
from octoprint_SpoolManagerExtended.InterruptedPrint import InterruptedPrint
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel

SPOOL_EVENT = "plugin_spoolmanagerextended_spool_weight_updated_after_print"
JOB_EVENT = "plugin_spoolmanagerextended_print_job_usage_booked"

JOB_PATH = "stand.gcode.3mf"
SLICED_LENGTH = 9440.0
PROGRESS = 0.62

#################################################################################### fakes


class FakeSettings:
    def get(self, keys):
        return {SettingsKeys.SETTINGS_KEY_CURRENCY_SYMBOL: "€"}.get(keys[0])


class FakeEventBus:
    def __init__(self):
        self.firedEvents = []

    def fire(self, eventName, payload=None):
        self.firedEvents.append((eventName, payload))


class FakeOdometer:
    def __init__(self, extrusion=None):
        self.extrusion = extrusion or []

    def getExtrusionAmount(self):
        return self.extrusion

    def reset_extruded_length(self):
        self.extrusion = [0.0] * len(self.extrusion)


class NotOnMoonraker:
    def _getConnectorParams(self):
        return None


class OnMoonraker:
    def __init__(self, filamentUsed):
        self.filamentUsed = filamentUsed

    def _getConnectorParams(self):
        return {"host": "printer.invalid", "port": 7125}

    def _httpGet(self, host, port, path, timeoutSeconds=5):
        return {
            "result": {
                "status": {
                    "print_stats": {
                        "filename": JOB_PATH,
                        "state": "cancelled",
                        "filament_used": self.filamentUsed,
                    }
                }
            }
        }


class FakeAnalysis:
    def __init__(self, usage):
        self.usage = usage

    def usageAtPosition(self, path, filePosition, fileSizeOnPrinter=None):
        return self.usage


class FakePlugin:
    commitOdometerData = SpoolmanagerPlugin.commitOdometerData
    _sendPayload2EventBus = SpoolmanagerPlugin._sendPayload2EventBus
    _addUsageToSpool = SpoolmanagerPlugin._addUsageToSpool
    _calculateWeight = SpoolmanagerPlugin._calculateWeight
    _moonrakerUsagePerTool = SpoolmanagerPlugin._moonrakerUsagePerTool
    _splitKlipperCount = SpoolmanagerPlugin._splitKlipperCount
    _moonrakerJobFilename = staticmethod(SpoolmanagerPlugin._moonrakerJobFilename)
    _moonrakerPrintStats = SpoolmanagerPlugin._moonrakerPrintStats
    _noteMoonrakerPrintStart = SpoolmanagerPlugin._noteMoonrakerPrintStart
    _readMoonrakerFilamentUsed = SpoolmanagerPlugin._readMoonrakerFilamentUsed
    _sdPositionUsagePerTool = SpoolmanagerPlugin._sdPositionUsagePerTool
    _progressUsagePerTool = SpoolmanagerPlugin._progressUsagePerTool
    _slicedLengthsPerTool = SpoolmanagerPlugin._slicedLengthsPerTool
    _printJobFileLocation = SpoolmanagerPlugin._printJobFileLocation
    _printJobIdentity = SpoolmanagerPlugin._printJobIdentity
    _logToolWithoutSpool = SpoolmanagerPlugin._logToolWithoutSpool
    _recordJobUsage = SpoolmanagerPlugin._recordJobUsage
    _jobUsageReportTools = SpoolmanagerPlugin._jobUsageReportTools
    api_getJobFilamentUsage = SpoolmanagerPlugin.api_getJobFilamentUsage
    JOB_USAGE_SPOOL_FIELDS = SpoolmanagerPlugin.JOB_USAGE_SPOOL_FIELDS
    MOONRAKER_FINISHED_PRINT_STATES = SpoolmanagerPlugin.MOONRAKER_FINISHED_PRINT_STATES
    MINIMUM_PRINT_DURATION_FOR_SLICED_USAGE = (
        SpoolmanagerPlugin.MINIMUM_PRINT_DURATION_FOR_SLICED_USAGE
    )

    def __init__(self, selectedSpools, slicedFilament, progress):
        self._settings = FakeSettings()
        self._identifier = "SpoolManagerExtended"
        self._event_bus = FakeEventBus()
        self._logger = logging.getLogger("test.progressusage")
        self._mqttManager = None
        self._printer = None
        self._u1RfidManager = NotOnMoonraker()
        self._lastPrintJobUsage = None
        self._slicedUsageAlreadyBooked = False
        self._isStreamedPrint = False
        self._interruptedPrint = InterruptedPrint(self._logger, "no such folder")
        self._lastSlicedLengths = (None, [])
        self._printJobStartedTimestamp = None
        self._usageCountedSince = None
        self._printJobStartFileLocation = ("printer", JOB_PATH)
        self._moonrakerUsageBooked = 0.0
        self._jobToolRuns = {}
        self._moonrakerFilamentCache = {}
        self._printJobUsageReported = False
        self._printJobUsagePerTool = {}
        self._printerUploadAnalysis = None
        self._printJobEndFilePosition = (None, None)
        self._sdPositionUsageBooked = False
        self._printJobEndProgress = progress
        self._progressUsageBooked = False
        self.slicedFilament = slicedFilament
        self.metaDataFilamentLengths = []
        self.myFilamentOdometer = FakeOdometer()
        self._selectedSpools = selectedSpools

    def loadSelectedSpools(self):
        return self._selectedSpools

    def _lastKnownSpoolOfTool(self, toolIndex):
        # a tool without a spool has none selected: the database always answers
        return None

    def _getCurrentJobFileLocation(self):
        return self._printJobStartFileLocation

    def _getFilamentMetaData(self, origin, path, plate=1):
        return self.slicedFilament

    def _readingFilamentMetaData(self):
        self.metaDataFilamentLengths = []
        for toolName, toolData in (self.slicedFilament or {}).items():
            toolIndex = int(toolName[4:])
            self.metaDataFilamentLengths += [0.0] * (
                toolIndex + 1 - len(self.metaDataFilamentLengths)
            )
            self.metaDataFilamentLengths[toolIndex] = toolData["length"]

    def _sendDataToClient(self, payloadDict):
        pass

    def events(self, eventName):
        return [
            payload for name, payload in self._event_bus.firedEvents if name == eventName
        ]


#################################################################################### tests


class _ProgressBookingTestCase(unittest.TestCase):
    def setUp(self):
        self.database = peewee.SqliteDatabase(":memory:")
        self.database.bind(MODELS)
        self.database.create_tables(MODELS)
        self.databaseManager = DatabaseManager(logging.getLogger("test.dbmanager"), False)
        self.databaseManager._database = self.database
        self.databaseManager._isConnected = True
        self.databaseManager.connectoToDatabase = lambda *a, **k: None
        self.databaseManager.closeDatabase = lambda *a, **k: None

    def tearDown(self):
        self.database.drop_tables(MODELS)
        self.database.close()

    def _spool(self, name="Bambu spool"):
        return SpoolModel.create(
            displayName=name,
            isActive=True,
            diameter=1.75,
            density=1.24,
            usedLength=0.0,
        )

    def _job(
        self,
        progress=PROGRESS,
        slicedFilament={"tool0": {"length": SLICED_LENGTH}},  # noqa: B006
        spools=None,
    ):
        if spools is None:
            spools = [self._spool()]
        plugin = FakePlugin(spools, slicedFilament, progress)
        plugin._databaseManager = self.databaseManager
        return spools, plugin


class TestBookingByProgress(_ProgressBookingTestCase):
    def test_canceledJobBooksTheSlicedShareUpToItsProgress(self):
        [spool], plugin = self._job()

        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)

        self.assertAlmostEqual(spool.usedLength, SLICED_LENGTH * PROGRESS)
        self.assertGreater(spool.usedWeight, 0.0)
        self.assertEqual(plugin.events(SPOOL_EVENT)[0]["source"], "progressEstimated")
        jobReport = plugin.events(JOB_EVENT)[0]
        self.assertEqual(jobReport["source"], "progressEstimated")
        self.assertAlmostEqual(
            jobReport["tools"][0]["usedLength"], SLICED_LENGTH * PROGRESS
        )

    def test_failedJobBooksItToo(self):
        [spool], plugin = self._job()

        plugin.commitOdometerData(printStatus="failed", printDuration=4264.0)

        self.assertAlmostEqual(spool.usedLength, SLICED_LENGTH * PROGRESS)
        self.assertEqual(plugin.events(JOB_EVENT)[0]["source"], "progressEstimated")

    def test_finishedJobBooksTheSlicedPlanAsBefore(self):
        [spool], plugin = self._job(progress=1.0)

        plugin.commitOdometerData(printStatus="success", printDuration=4264.0)

        self.assertEqual(spool.usedLength, SLICED_LENGTH)
        self.assertEqual(plugin.events(JOB_EVENT)[0]["source"], "slicedMetaData")

    def test_theEndReportedTwiceBooksOnce(self):
        [spool], plugin = self._job()

        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)
        plugin.commitOdometerData(printStatus="canceled", printDuration=4265.0)

        self.assertAlmostEqual(spool.usedLength, SLICED_LENGTH * PROGRESS)

    def test_aJobThatEndedWithinAMinuteBooksNothing(self):
        [spool], plugin = self._job()

        plugin.commitOdometerData(printStatus="canceled", printDuration=30.0)

        self.assertEqual(spool.usedLength, 0.0)

    def test_withoutAProgressNothingIsBooked(self):
        [spool], plugin = self._job(progress=None)

        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)

        self.assertEqual(spool.usedLength, 0.0)
        # the end is still reported, with nothing on the tool
        self.assertEqual(len(plugin.events(JOB_EVENT)), 1)

    def test_aProgressOfZeroBooksNothing(self):
        [spool], plugin = self._job(progress=0.0)

        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)

        self.assertEqual(spool.usedLength, 0.0)

    def test_aStreamedJobKeepsItsOdometerValue(self):
        [spool], plugin = self._job()
        plugin._printJobStartFileLocation = ("local", JOB_PATH)
        plugin.myFilamentOdometer = FakeOdometer([1234.5])

        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)

        self.assertEqual(spool.usedLength, 1234.5)
        self.assertEqual(plugin.events(JOB_EVENT)[0]["source"], "odometer")

    def test_aToolTheOdometerMissedIsNotEstimatedWhenAnotherWasCounted(self):
        # counted usage on one tool means the job was streamed: no estimate on top
        spools = [self._spool("T0"), self._spool("T1")]
        _, plugin = self._job(
            slicedFilament={"tool0": {"length": 100.0}, "tool1": {"length": 200.0}},
            spools=spools,
        )
        plugin.myFilamentOdometer = FakeOdometer([80.0, 0.0])

        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)

        self.assertEqual(spools[0].usedLength, 80.0)
        self.assertEqual(spools[1].usedLength, 0.0)

    def test_aPauseThatBookedCountedUsageBlocksTheEstimate(self):
        [spool], plugin = self._job()
        plugin.myFilamentOdometer = FakeOdometer([500.0])

        plugin.commitOdometerData(printStatus="paused", printDuration=1200.0)
        self.assertEqual(spool.usedLength, 500.0)

        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)
        self.assertEqual(spool.usedLength, 500.0)

    def test_aPauseThatCountedNothingStillAllowsTheEstimate(self):
        # a connector printer: the pause books 0mm, the cancel the estimate
        [spool], plugin = self._job()

        plugin.commitOdometerData(printStatus="paused", printDuration=1200.0)
        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)

        self.assertAlmostEqual(spool.usedLength, SLICED_LENGTH * PROGRESS)

    def test_aMultiToolJobIsSplitBySlicedShares(self):
        spools = [self._spool("T0"), self._spool("T1"), self._spool("T2")]
        _, plugin = self._job(
            progress=0.5,
            slicedFilament={"tool0": {"length": 100.0}, "tool2": {"length": 300.0}},
            spools=spools,
        )

        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)

        self.assertEqual(spools[0].usedLength, 50.0)
        self.assertEqual(spools[1].usedLength, 0.0)
        self.assertEqual(spools[2].usedLength, 150.0)

    def test_theSdFilePositionWinsOverTheProgress(self):
        [spool], plugin = self._job()
        plugin._printerUploadAnalysis = FakeAnalysis({"tool0": {"length": 98.76}})
        plugin._printJobEndFilePosition = (123456, 456789)

        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)

        self.assertEqual(spool.usedLength, 98.76)
        self.assertEqual(plugin.events(JOB_EVENT)[0]["source"], "sdPositionEstimated")

    def test_klippersCountWinsOverTheProgress(self):
        [spool], plugin = self._job()
        plugin._u1RfidManager = OnMoonraker(filamentUsed=5737.0)

        plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)

        self.assertEqual(spool.usedLength, 5737.0)
        self.assertEqual(plugin.events(JOB_EVENT)[0]["source"], "moonraker")

    def test_toolWithoutSpoolWarnsWithTheEstimate(self):
        _, plugin = self._job(spools=[None])

        with self.assertLogs(plugin._logger, level="DEBUG") as logs:
            plugin.commitOdometerData(printStatus="canceled", printDuration=4264.0)

        warnings = [
            record.getMessage()
            for record in logs.records
            if record.levelno >= logging.WARNING
        ]
        self.assertEqual(len(warnings), 1)
        self.assertIn("printed up to the reported progress", warnings[0])
        self.assertIn("progressEstimated", warnings[0])


class TestJobEndProgress(unittest.TestCase):
    def _plugin(self, currentData=None, failing=False):
        def get_current_data():
            if failing:
                raise RuntimeError("no printer")
            return currentData

        plugin = types.SimpleNamespace(
            _printer=types.SimpleNamespace(get_current_data=get_current_data),
            _logger=logging.getLogger("test.jobendprogress"),
            _isProgressOutdated=False,
        )
        plugin._printerCompletion = types.MethodType(
            SpoolmanagerPlugin._printerCompletion, plugin
        )
        return plugin

    def test_theEventPayloadIsTakenFirst(self):
        # PRINT_CANCELLED carries int(progress * 100)
        plugin = self._plugin({"progress": {"completion": 10.0}})
        self.assertEqual(
            0.62, SpoolmanagerPlugin._jobEndProgress(plugin, {"progress": 62})
        )

    def test_thePrintersCompletionIsTheFallback(self):
        plugin = self._plugin({"progress": {"completion": 37.5}})
        self.assertEqual(0.375, SpoolmanagerPlugin._jobEndProgress(plugin, {}))
        self.assertEqual(0.375, SpoolmanagerPlugin._jobEndProgress(plugin, None))

    def test_aLostConnectionTellsAFraction(self):
        # PRINT_FAILED carries the progress as OctoPrint keeps it, and 0 without one
        plugin = self._plugin({"progress": {"completion": 10.0}})
        for progress in (0.62, 1.0, 0.004, 0):
            payload = {"reason": "error", "progress": progress}
            self.assertEqual(
                progress, SpoolmanagerPlugin._jobEndProgress(plugin, payload)
            )

    def test_anythingElseIsAPercentage(self):
        for payload in (
            {"reason": "cancelled", "progress": 1},
            # what the printer's completion was when it paused
            {"progress": 1.0},
            # should OctoPrint tell it like in the other events one day
            {"reason": "error", "progress": 1},
        ):
            self.assertEqual(
                0.01, SpoolmanagerPlugin._jobEndProgress(self._plugin({}), payload)
            )
        payload = {"reason": "error", "progress": 40.0}
        self.assertEqual(
            0.4, SpoolmanagerPlugin._jobEndProgress(self._plugin({}), payload)
        )
        # and the completion is a percentage even then
        plugin = self._plugin({"progress": {"completion": 0.5}})
        self.assertEqual(
            0.005, SpoolmanagerPlugin._jobEndProgress(plugin, {"reason": "error"})
        )

    def test_outOfRangeValuesAreClamped(self):
        plugin = self._plugin({})
        self.assertEqual(
            1.0, SpoolmanagerPlugin._jobEndProgress(plugin, {"progress": 130})
        )
        self.assertEqual(
            0.0, SpoolmanagerPlugin._jobEndProgress(plugin, {"progress": -1})
        )

    def test_thatOfThePrintBeforeIsNone(self):
        plugin = self._plugin({"progress": {"completion": 100.0}})
        plugin._isProgressOutdated = True
        for payload in ({"reason": "error", "progress": 1.0}, {"progress": 100}, None):
            self.assertIsNone(SpoolmanagerPlugin._jobEndProgress(plugin, payload))

    def test_nothingKnownIsNone(self):
        self.assertIsNone(SpoolmanagerPlugin._jobEndProgress(self._plugin({}), {}))
        self.assertIsNone(
            SpoolmanagerPlugin._jobEndProgress(self._plugin(failing=True), None)
        )
        self.assertIsNone(
            SpoolmanagerPlugin._jobEndProgress(self._plugin({}), {"progress": "n/a"})
        )


if __name__ == "__main__":
    unittest.main()
