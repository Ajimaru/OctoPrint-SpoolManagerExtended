# Tests for booking a printer-storage job on a Moonraker printer by what Klipper counted,
# and for the job-level report print_job_usage_booked / api_getJobFilamentUsage().
#
# Run with:  python -m pytest --import-mode=importlib \
#                octoprint_SpoolManagerExtended/test/test_MoonrakerPrintUsage.py

import copy
import datetime
import io
import logging
import os
import tempfile
import unittest
from types import SimpleNamespace

import peewee

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.DatabaseManager import MODELS, DatabaseManager
from octoprint_SpoolManagerExtended.InterruptedPrint import InterruptedPrint
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel

SPOOL_EVENT = "plugin_spoolmanagerextended_spool_weight_updated_after_print"
JOB_EVENT = "plugin_spoolmanagerextended_print_job_usage_booked"

JOB_PATH = "job.gcode"
SLICED_LENGTH = 31260.58
COUNTED_LENGTH = 31257.78
CANCELED_COUNT = 5737.0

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
    # a connector print: nothing streamed through OctoPrint, so nothing counted
    def __init__(self, extrusionAmounts=None):
        self.extrusionAmounts = extrusionAmounts or {}

    def getExtrusionAmount(self):
        return self.extrusionAmounts

    def reset_extruded_length(self):
        pass


class FakeMoonraker:
    # stands in for U1RfidManager's Moonraker helpers
    def __init__(self):
        self.printStats = None  # None: Moonraker unreachable
        self.requestedPaths = []

    def _getConnectorParams(self):
        return {"host": "printer.invalid", "port": 7125}

    def _httpGet(self, host, port, path, timeoutSeconds=5):
        self.requestedPaths.append(path)
        if self.printStats is None:
            return None
        return {"result": {"status": {"print_stats": self.printStats}}}


def _productionMethod(name):
    # getattr, so this module still loads against code that predates the method
    return getattr(SpoolmanagerPlugin, name, None)


class FakePlugin:
    commitOdometerData = SpoolmanagerPlugin.commitOdometerData
    _sendPayload2EventBus = SpoolmanagerPlugin._sendPayload2EventBus
    _addUsageToSpool = SpoolmanagerPlugin._addUsageToSpool
    _calculateWeight = SpoolmanagerPlugin._calculateWeight
    _moonrakerUsagePerTool = _productionMethod("_moonrakerUsagePerTool")
    _sdPositionUsagePerTool = _productionMethod("_sdPositionUsagePerTool")
    _progressUsagePerTool = _productionMethod("_progressUsagePerTool")
    _moonrakerJobFilename = staticmethod(_productionMethod("_moonrakerJobFilename"))
    _moonrakerPrintStats = _productionMethod("_moonrakerPrintStats")
    _noteMoonrakerPrintStart = _productionMethod("_noteMoonrakerPrintStart")
    _readMoonrakerFilamentUsed = _productionMethod("_readMoonrakerFilamentUsed")
    _slicedLengthsPerTool = _productionMethod("_slicedLengthsPerTool")
    _isMoonrakerConnection = SpoolmanagerPlugin._isMoonrakerConnection
    _startReadingToolRuns = _productionMethod("_startReadingToolRuns")
    _readToolRuns = _productionMethod("_readToolRuns")
    _openJobFile = _productionMethod("_openJobFile")
    _splitKlipperCount = _productionMethod("_splitKlipperCount")
    _printJobFileLocation = _productionMethod("_printJobFileLocation")
    _printJobIdentity = _productionMethod("_printJobIdentity")
    _logToolWithoutSpool = _productionMethod("_logToolWithoutSpool")
    _recordJobUsage = _productionMethod("_recordJobUsage")
    _jobUsageReportTools = _productionMethod("_jobUsageReportTools")
    JOB_USAGE_SPOOL_FIELDS = getattr(SpoolmanagerPlugin, "JOB_USAGE_SPOOL_FIELDS", None)
    api_getJobFilamentUsage = _productionMethod("api_getJobFilamentUsage")
    MOONRAKER_FINISHED_PRINT_STATES = getattr(
        SpoolmanagerPlugin, "MOONRAKER_FINISHED_PRINT_STATES", None
    )
    MINIMUM_PRINT_DURATION_FOR_SLICED_USAGE = (
        SpoolmanagerPlugin.MINIMUM_PRINT_DURATION_FOR_SLICED_USAGE
    )

    def __init__(self, selectedSpools, slicedFilament, extrusionAmounts=None):
        self._settings = FakeSettings()
        self._identifier = "SpoolManagerExtended"
        self._event_bus = FakeEventBus()
        self._logger = logging.getLogger("test.moonrakerusage")
        self._mqttManager = None
        self._printer = None
        self._u1RfidManager = FakeMoonraker()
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
        self._printerUploadAnalysis = None
        self._printJobEndFilePosition = (None, None)
        self._sdPositionUsageBooked = False
        self._printJobEndProgress = None
        self._progressUsageBooked = False
        self._printJobUsageReported = False
        self._printJobUsagePerTool = {}
        self.currentJobLocation = ("printer", JOB_PATH)
        self.slicedFilament = slicedFilament
        self.filamentMetaDataRequests = []
        self.metaDataFilamentLengths = []
        self.myFilamentOdometer = FakeOdometer(extrusionAmounts)
        self._selectedSpools = selectedSpools

    def loadSelectedSpools(self):
        return self._selectedSpools

    def _lastKnownSpoolOfTool(self, toolIndex):
        # a tool without a spool has none selected: the database always answers
        return None

    def _getCurrentJobFileLocation(self):
        return self.currentJobLocation

    def _getFilamentMetaData(self, origin, path, plate=1):
        self.filamentMetaDataRequests.append((origin, path, plate))
        return self.slicedFilament

    def _readingFilamentMetaData(self):
        # what the production method makes of the same metadata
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


class _BookingTestCase(unittest.TestCase):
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

    def _spool(self, displayName):
        return SpoolModel.create(
            displayName=displayName,
            isActive=True,
            diameter=1.75,
            density=1.04,
            usedLength=0.0,
        )

    def _plugin(self, selectedSpools, slicedFilament, extrusionAmounts=None):
        plugin = FakePlugin(selectedSpools, slicedFilament, extrusionAmounts)
        plugin._databaseManager = self.databaseManager
        return plugin

    def _singleToolJob(self, **printStats):
        # a job sliced for tool 3 only
        spool = self._spool("Tool 3 spool")
        plugin = self._plugin(
            [None, None, None, spool], {"tool3": {"length": SLICED_LENGTH}}
        )
        if printStats:
            plugin._u1RfidManager.printStats = dict(filename=JOB_PATH, **printStats)
        return spool, plugin


class TestBookingWhatKlipperCounted(_BookingTestCase):
    def test_canceledJobBooksWhatKlipperExtruded(self):
        spool, plugin = self._singleToolJob(
            state="cancelled", filament_used=CANCELED_COUNT
        )

        plugin.commitOdometerData(printStatus="canceled", printDuration=2820.0)

        self.assertEqual(spool.usedLength, CANCELED_COUNT)
        events = plugin.events(SPOOL_EVENT)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["toolId"], 3)
        self.assertEqual(events[0]["usedLength"], CANCELED_COUNT)
        self.assertEqual(events[0]["source"], "moonraker")
        self.assertEqual(events[0]["printStatus"], "canceled")

    def test_failedJobBooksWhatKlipperExtruded(self):
        spool, plugin = self._singleToolJob(state="error", filament_used=CANCELED_COUNT)

        plugin.commitOdometerData(printStatus="failed", printDuration=2820.0)

        self.assertEqual(spool.usedLength, CANCELED_COUNT)
        self.assertEqual(plugin.events(SPOOL_EVENT)[0]["source"], "moonraker")

    def test_successfulJobBooksTheCountRatherThanTheSlicedPlan(self):
        spool, plugin = self._singleToolJob(
            state="complete", filament_used=COUNTED_LENGTH
        )

        plugin.commitOdometerData(printStatus="success", printDuration=13800.0)

        self.assertEqual(spool.usedLength, COUNTED_LENGTH)
        self.assertEqual(plugin.events(SPOOL_EVENT)[0]["source"], "moonraker")

    def test_jobOnSeveralToolsIsSplitBySlicedShares(self):
        # Klipper keeps one count per job
        firstSpool = self._spool("Tool 0 spool")
        thirdSpool = self._spool("Tool 2 spool")
        plugin = self._plugin(
            [firstSpool, None, thirdSpool],
            {"tool0": {"length": 1000.0}, "tool2": {"length": 3000.0}},
        )
        plugin._u1RfidManager.printStats = {
            "filename": JOB_PATH,
            "state": "complete",
            "filament_used": 2000.0,
        }

        plugin.commitOdometerData(printStatus="success", printDuration=3600.0)

        self.assertEqual(firstSpool.usedLength, 500.0)
        self.assertEqual(thirdSpool.usedLength, 1500.0)
        self.assertEqual(
            {event["source"] for event in plugin.events(SPOOL_EVENT)},
            {"moonrakerEstimated"},
        )

    def test_jobClearedBeforeItsEndIsTakenFromItsStart(self):
        # a connector may clear the current job before the end event arrives
        spool, plugin = self._singleToolJob(
            state="cancelled", filament_used=CANCELED_COUNT
        )
        plugin.currentJobLocation = (None, None)

        plugin.commitOdometerData(printStatus="canceled", printDuration=2820.0)

        self.assertEqual(spool.usedLength, CANCELED_COUNT)

    def test_repeatedEndEventBooksTheCountOnce(self):
        spool, plugin = self._singleToolJob(
            state="complete", filament_used=COUNTED_LENGTH
        )

        plugin.commitOdometerData(printStatus="success", printDuration=13800.0)
        plugin.commitOdometerData(printStatus="success", printDuration=13801.0)

        self.assertEqual(spool.usedLength, COUNTED_LENGTH)
        self.assertEqual(len(plugin.events(SPOOL_EVENT)), 1)
        self.assertEqual(len(plugin.events(JOB_EVENT)), 1)
        self.assertEqual(
            plugin._lastPrintJobUsage["tools"][3]["usedLength"], COUNTED_LENGTH
        )


class FakeConnection:
    def __init__(self, content):
        self.content = content
        self.requestedPaths = []

    def download_printer_file(self, path):
        self.requestedPaths.append(path)
        if self.content is None:
            raise OSError("simulated download failure")
        return io.BytesIO(self.content)


class TestSplitOfAJobOnSeveralTools(_BookingTestCase):
    # tool 2 prints the first layers, tool 0 most of the rest
    FILE = b"M83\nT2\nG1 E400\nT0\nG1 E1000\nT2\nG1 E600\nT0\nG1 E2000\n"
    SLICED = {"tool0": {"length": 3000.0}, "tool2": {"length": 1000.0}}

    def setUp(self):
        super().setUp()
        self.firstSpool = self._spool("Tool 0 spool")
        self.thirdSpool = self._spool("Tool 2 spool")
        self.plugin = self._plugin([self.firstSpool, None, self.thirdSpool], self.SLICED)
        self.connection = FakeConnection(self.FILE)
        self.plugin._printer = SimpleNamespace(_connection=self.connection)

    def _startJob(self):
        self.plugin._readingFilamentMetaData()
        thread = self.plugin._startReadingToolRuns()
        if thread is not None:
            thread.join(10)
        return thread

    def _endJob(self, printStatus, state, filamentUsed):
        self.plugin._u1RfidManager.printStats = {
            "filename": JOB_PATH,
            "state": state,
            "filament_used": filamentUsed,
        }
        self.plugin.commitOdometerData(printStatus=printStatus, printDuration=1800.0)

    def _sources(self):
        return {event["source"] for event in self.plugin.events(SPOOL_EVENT)}

    def test_canceledJobBooksWhatEachToolHadPrinted(self):
        self._startJob()

        self._endJob("canceled", "cancelled", 500.0)

        self.assertAlmostEqual(self.thirdSpool.usedLength, 400.0)
        self.assertAlmostEqual(self.firstSpool.usedLength, 100.0)
        self.assertEqual(self._sources(), {"moonraker"})

    def test_finishedJobBooksWhatEachToolHasInTheFile(self):
        self._startJob()

        self._endJob("success", "complete", 4000.0)

        self.assertAlmostEqual(self.thirdSpool.usedLength, 1000.0)
        self.assertAlmostEqual(self.firstSpool.usedLength, 3000.0)
        self.assertEqual(self._sources(), {"moonraker"})

    def test_finishedJobWithSkippedObjectsIsSplitByTheSharesOfTheFile(self):
        # the count ends below that of the file, and yet all of the file was printed
        self._startJob()

        self._endJob("success", "complete", 2000.0)

        self.assertAlmostEqual(self.thirdSpool.usedLength, 500.0)
        self.assertAlmostEqual(self.firstSpool.usedLength, 1500.0)
        self.assertEqual(self._sources(), {"moonrakerEstimated"})

    def test_restOfAnEndReportedTwiceGoesToTheToolThatPrintedIt(self):
        self._startJob()

        self._endJob("canceled", "cancelled", 300.0)
        self._endJob("canceled", "cancelled", 500.0)

        self.assertAlmostEqual(self.thirdSpool.usedLength, 400.0)
        self.assertAlmostEqual(self.firstSpool.usedLength, 100.0)

    def test_fileThatCannotBeReadLeavesTheSlicedShares(self):
        self.connection.content = None
        self._startJob()

        self._endJob("canceled", "cancelled", 400.0)

        self.assertAlmostEqual(self.thirdSpool.usedLength, 100.0)
        self.assertAlmostEqual(self.firstSpool.usedLength, 300.0)
        self.assertEqual(self._sources(), {"moonrakerEstimated"})

    def test_fileOfTheJobBeforeIsNotUsed(self):
        self._startJob()
        self.connection.content = None
        self._startJob()

        self._endJob("canceled", "cancelled", 400.0)

        self.assertAlmostEqual(self.thirdSpool.usedLength, 100.0)

    def test_fileOfALocalJobIsReadFromTheUploads(self):
        with tempfile.TemporaryDirectory() as folder:
            pathOnDisk = os.path.join(folder, JOB_PATH)
            with open(pathOnDisk, "wb") as gcodeFile:
                gcodeFile.write(self.FILE)
            self.plugin._file_manager = SimpleNamespace(
                path_on_disk=lambda origin, path: pathOnDisk
            )
            self.plugin._printJobStartFileLocation = ("local", JOB_PATH)

            self._startJob()

        self.assertEqual(self.connection.requestedPaths, [])
        self.assertAlmostEqual(4000.0, self.plugin._jobToolRuns["runs"].total)

    def test_fileOfAJobOnOneToolIsNotRead(self):
        self.plugin.slicedFilament = {"tool2": {"length": 1000.0}}

        self.assertIsNone(self._startJob())
        self.assertEqual(self.connection.requestedPaths, [])

    def test_fileOnAnotherPrinterIsNotRead(self):
        self.plugin._u1RfidManager._getConnectorParams = lambda: None

        self.assertIsNone(self._startJob())
        self.assertEqual(self.connection.requestedPaths, [])


class TestWhenKlipperCountIsNotUsed(_BookingTestCase):
    def test_countOfAnotherJobIsIgnored(self):
        spool, plugin = self._singleToolJob(
            state="complete", filament_used=COUNTED_LENGTH
        )
        plugin._u1RfidManager.printStats["filename"] = "other.gcode"

        plugin.commitOdometerData(printStatus="success", printDuration=13800.0)

        self.assertEqual(spool.usedLength, SLICED_LENGTH)
        self.assertEqual(plugin.events(SPOOL_EVENT)[0]["source"], "slicedMetaData")

    def test_countThatIsNotFinalIsIgnored(self):
        spool, plugin = self._singleToolJob(
            state="printing", filament_used=COUNTED_LENGTH
        )

        plugin.commitOdometerData(printStatus="success", printDuration=13800.0)

        self.assertEqual(spool.usedLength, SLICED_LENGTH)

    def test_unreachableMoonrakerLeavesTheSlicedFallback(self):
        spool, plugin = self._singleToolJob()

        plugin.commitOdometerData(printStatus="success", printDuration=13800.0)

        self.assertEqual(spool.usedLength, SLICED_LENGTH)
        self.assertEqual(plugin.events(SPOOL_EVENT)[0]["source"], "slicedMetaData")

    def test_errorWhileReadingTheCountLeavesTheSlicedFallback(self):
        spool, plugin = self._singleToolJob(
            state="complete", filament_used=COUNTED_LENGTH
        )

        def failingMetaData(*args, **kwargs):
            raise RuntimeError("simulated metadata failure")

        plugin._getFilamentMetaData = failingMetaData

        plugin.commitOdometerData(printStatus="success", printDuration=13800.0)

        self.assertEqual(spool.usedLength, SLICED_LENGTH)
        self.assertEqual(len(plugin.events(JOB_EVENT)), 1)

    def test_jobTheOdometerCountedKeepsTheOdometer(self):
        # a job OctoPrint streamed itself: what the odometer counted is booked
        spool = self._spool("Streamed job spool")
        plugin = self._plugin(
            [spool], {"tool0": {"length": SLICED_LENGTH}}, extrusionAmounts={0: 250.0}
        )
        plugin.currentJobLocation = ("local", JOB_PATH)
        plugin._printJobStartFileLocation = ("local", JOB_PATH)
        plugin._u1RfidManager.printStats = dict(
            filename=".octoprint/" + JOB_PATH,
            state="complete",
            filament_used=COUNTED_LENGTH,
        )

        plugin.commitOdometerData(printStatus="success", printDuration=600.0)

        self.assertEqual(spool.usedLength, 250.0)
        self.assertEqual(plugin.events(SPOOL_EVENT)[0]["source"], "odometer")

    def test_pauseAndMidPrintSpoolChangeDoNotAskMoonraker(self):
        # only the job's end books Klipper's count, so it is booked whole, once
        spool, plugin = self._singleToolJob(state="paused", filament_used=CANCELED_COUNT)

        plugin.commitOdometerData(printStatus="paused", printDuration=1200.0)
        plugin.commitOdometerData()

        self.assertEqual(plugin._u1RfidManager.requestedPaths, [])
        self.assertEqual(spool.usedLength, 0.0)


class TestLocalJobOnMoonraker(_BookingTestCase):
    # A job from OctoPrint's own storage on a Moonraker printer: the connector uploads it
    # and Klipper prints it as ".octoprint/<file name>", so the odometer counts nothing.

    LOCAL_PATH = "folder/" + JOB_PATH

    def _localJob(self, **printStats):
        spool, plugin = self._singleToolJob()
        plugin.currentJobLocation = ("local", self.LOCAL_PATH)
        plugin._printJobStartFileLocation = ("local", self.LOCAL_PATH)
        plugin._u1RfidManager.printStats = dict(
            filename=".octoprint/" + JOB_PATH, **printStats
        )
        return spool, plugin

    def test_successfulLocalJobBooksWhatKlipperCounted(self):
        spool, plugin = self._localJob(state="complete", filament_used=COUNTED_LENGTH)

        plugin.commitOdometerData(printStatus="success", printDuration=13800.0)

        self.assertEqual(spool.usedLength, COUNTED_LENGTH)
        self.assertEqual(plugin.events(SPOOL_EVENT)[0]["source"], "moonraker")

    def test_canceledLocalJobBooksWhatKlipperExtruded(self):
        spool, plugin = self._localJob(state="cancelled", filament_used=CANCELED_COUNT)

        plugin.commitOdometerData(printStatus="canceled", printDuration=2820.0)

        self.assertEqual(spool.usedLength, CANCELED_COUNT)
        self.assertEqual(plugin.events(SPOOL_EVENT)[0]["source"], "moonraker")

    def test_printerFileOfTheSameNameIsNotThisJob(self):
        spool, plugin = self._localJob(state="complete", filament_used=COUNTED_LENGTH)
        plugin._u1RfidManager.printStats["filename"] = JOB_PATH

        plugin.commitOdometerData(printStatus="success", printDuration=13800.0)

        self.assertEqual(spool.usedLength, SLICED_LENGTH)
        self.assertEqual(plugin.events(SPOOL_EVENT)[0]["source"], "slicedMetaData")


class TestToolWithoutSpool(_BookingTestCase):
    # A printer lists all of its tools, a job mostly uses a few. Only a tool the job put
    # filament through is worth a warning when it has no spool - that usage is lost.

    def _commit(self, plugin, **kwargs):
        with self.assertLogs(plugin._logger, level="DEBUG") as logs:
            plugin.commitOdometerData(**kwargs)
        return [
            record.getMessage()
            for record in logs.records
            if record.levelno >= logging.WARNING
        ]

    def test_toolsTheJobDoesNotUseDoNotWarn(self):
        # a U1 job on tool 3 left "Tool 0/1/2: No spool selected" warnings at its end
        spool, plugin = self._singleToolJob(
            state="complete", filament_used=COUNTED_LENGTH
        )

        warnings = self._commit(plugin, printStatus="success", printDuration=13800.0)

        self.assertEqual(warnings, [])
        self.assertEqual(spool.usedLength, COUNTED_LENGTH)

    def test_toolKlipperCountedForWarnsWithTheCount(self):
        # CANCELED_COUNT, not SLICED_LENGTH: the warning names what was lost, not the plan
        spool = self._spool("Tool 0 spool")
        plugin = self._plugin(
            [spool, None, None, None], {"tool3": {"length": SLICED_LENGTH}}
        )
        plugin._u1RfidManager.printStats = {
            "filename": JOB_PATH,
            "state": "cancelled",
            "filament_used": CANCELED_COUNT,
        }

        warnings = self._commit(plugin, printStatus="canceled", printDuration=2820.0)

        self.assertEqual(
            warnings,
            [
                "Tool 3: 5737.0mm counted by Klipper (moonraker), but no spool is "
                "selected - this usage is not booked"
            ],
        )

    def test_toolTheJobIsSlicedForWarnsWithoutKlipper(self):
        # Moonraker unreachable (or not a Moonraker printer): the sliced plan tells which
        # tools the job uses
        spool = self._spool("Tool 3 spool")
        plugin = self._plugin(
            [None, None, None, spool],
            {"tool1": {"length": 1234.5}, "tool3": {"length": SLICED_LENGTH}},
        )

        warnings = self._commit(plugin, printStatus="success", printDuration=13800.0)

        self.assertEqual(
            warnings,
            [
                "Tool 1: job is sliced for 1234.5mm on this tool, but no spool is "
                "selected - this usage is not booked"
            ],
        )

    def test_extrudedFilamentWarnsWithTheOdometerValue(self):
        # 812.3 is what the odometer counted - the sliced 900.0 must not stand in for it
        spool = self._spool("Tool 1 spool")
        plugin = self._plugin(
            [None, spool],
            {"tool0": {"length": 900.0}},
            extrusionAmounts=[812.3, 0.0],
        )
        plugin.currentJobLocation = ("local", JOB_PATH)
        plugin._printJobStartFileLocation = ("local", JOB_PATH)

        warnings = self._commit(plugin, printStatus="canceled", printDuration=600.0)

        self.assertEqual(
            warnings,
            [
                "Tool 0: 812.3mm extruded, but no spool is selected - this usage is "
                "not booked"
            ],
        )

    def test_midPrintCommitWarnsOnlyForWhatWasExtruded(self):
        # a spool change mid-print: the rest of the sliced plan is still to come, so only
        # what went through a tool so far counts - and the job's metadata is not read
        plugin = self._plugin(
            [None, None, None, None],
            {"tool2": {"length": 1000.0}, "tool3": {"length": SLICED_LENGTH}},
            extrusionAmounts=[0.0, 0.0, 0.0, 412.7],
        )

        warnings = self._commit(plugin)

        self.assertEqual(
            warnings,
            [
                "Tool 3: 412.7mm extruded, but no spool is selected - this usage is "
                "not booked"
            ],
        )
        self.assertEqual(plugin.filamentMetaDataRequests, [])

    def test_jobMetadataIsNotReadWhenEveryToolHasASpool(self):
        firstSpool = self._spool("Tool 0 spool")
        secondSpool = self._spool("Tool 1 spool")
        plugin = self._plugin(
            [firstSpool, secondSpool], {}, extrusionAmounts=[100.0, 200.0]
        )
        plugin.currentJobLocation = ("local", JOB_PATH)
        plugin._printJobStartFileLocation = ("local", JOB_PATH)

        warnings = self._commit(plugin, printStatus="success", printDuration=600.0)

        self.assertEqual(warnings, [])
        self.assertEqual(plugin.filamentMetaDataRequests, [])


class TestJobUsageReport(_BookingTestCase):
    def test_reportCarriesTheSnapshotAndTheJob(self):
        spool, plugin = self._singleToolJob(
            state="complete", filament_used=COUNTED_LENGTH
        )
        startedAt = datetime.datetime(2026, 9, 24, 19, 5, 0)
        plugin._printJobStartedTimestamp = startedAt.timestamp()
        plugin.currentJobLocation = ("printer", "folder/" + JOB_PATH)
        plugin._u1RfidManager.printStats["filename"] = "folder/" + JOB_PATH

        plugin.commitOdometerData(printStatus="success", printDuration=13800.0)

        reports = plugin.events(JOB_EVENT)
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0], plugin._lastPrintJobUsage)
        self.assertEqual(
            reports[0]["job"],
            {
                "origin": "printer",
                "path": "folder/" + JOB_PATH,
                "name": JOB_PATH,
                "printStartDateTime": startedAt.isoformat(),
            },
        )
        self.assertEqual(reports[0]["printStatus"], "success")
        self.assertEqual(reports[0]["tools"][3]["usedLength"], COUNTED_LENGTH)
        self.assertEqual(reports[0]["tools"][3]["databaseId"], spool.databaseId)

    def test_reportIsSentAlsoWhenNothingWasBooked(self):
        # Moonraker unreachable and no sliced fallback for a cancel: nothing to book, yet
        # a consumer waiting for the report must get it
        spool, plugin = self._singleToolJob()

        plugin.commitOdometerData(printStatus="canceled", printDuration=2820.0)

        reports = plugin.events(JOB_EVENT)
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["printStatus"], "canceled")
        self.assertEqual(reports[0]["tools"], [None, None, None, None])

    def test_reportIsACopy(self):
        spool, plugin = self._singleToolJob(
            state="complete", filament_used=COUNTED_LENGTH
        )

        plugin.commitOdometerData(printStatus="success", printDuration=13800.0)
        plugin.events(JOB_EVENT)[0]["tools"][3]["usedLength"] = 0.0

        self.assertEqual(
            plugin._lastPrintJobUsage["tools"][3]["usedLength"], COUNTED_LENGTH
        )

    def test_noReportForPauseOrMidPrintSpoolChange(self):
        spool, plugin = self._singleToolJob()

        plugin.commitOdometerData(printStatus="paused", printDuration=1200.0)
        plugin.commitOdometerData()

        self.assertEqual(plugin.events(JOB_EVENT), [])


class TestJobFilamentUsageApi(_BookingTestCase):
    SLICED = {
        "tool0": {"length": 0.0, "volume": 0.0},
        "tool3": {"length": 42117.06, "volume": 101.3},
    }

    def test_usageByPhysicalToolsWithoutUnusedTools(self):
        plugin = self._plugin([], copy.deepcopy(self.SLICED))

        self.assertEqual(
            plugin.api_getJobFilamentUsage(),
            {"tool3": {"length": 42117.06, "volume": 101.3}},
        )
        self.assertEqual(plugin.filamentMetaDataRequests, [("printer", JOB_PATH, 1)])

    def test_usageForAnExplicitFile(self):
        plugin = self._plugin([], copy.deepcopy(self.SLICED))

        plugin.api_getJobFilamentUsage("local", "other.gcode")

        self.assertEqual(plugin.filamentMetaDataRequests, [("local", "other.gcode", 1)])

    def test_plateOfAJobReportedWithoutItsFolder(self):
        plugin = self._plugin([], copy.deepcopy(self.SLICED))
        plugin._printer = SimpleNamespace(current_job=SimpleNamespace(plate=3))

        for path in (JOB_PATH, "folder/" + JOB_PATH, "folder/other.gcode"):
            plugin.api_getJobFilamentUsage("printer", path)

        self.assertEqual(
            [plate for _, _, plate in plugin.filamentMetaDataRequests], [3, 3, 1]
        )

    def test_resultIsACopy(self):
        plugin = self._plugin([], copy.deepcopy(self.SLICED))

        plugin.api_getJobFilamentUsage()["tool3"]["length"] = 0.0

        self.assertEqual(plugin.slicedFilament["tool3"]["length"], 42117.06)

    def test_noneWithoutJobOrMetadata(self):
        plugin = self._plugin([], copy.deepcopy(self.SLICED))
        plugin.currentJobLocation = (None, None)
        plugin._printJobStartFileLocation = (None, None)
        self.assertIsNone(plugin.api_getJobFilamentUsage())

        plugin = self._plugin([], None)
        self.assertIsNone(plugin.api_getJobFilamentUsage())


if __name__ == "__main__":
    unittest.main()
