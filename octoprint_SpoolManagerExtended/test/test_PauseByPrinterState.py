# Tests for the pause of a print as the printer's state tells it. The Bambu connector
# sends no PRINT_PAUSED, reports a resumed print as started again, and reports no end at
# all for a print that is canceled during a pause. Until a print prints, it may report
# the end of the print before as the end of the new one.
#
# Run with:  .venv/bin/python -m pytest
# octoprint_SpoolManagerExtended/test/test_PauseByPrinterState.py

import datetime
import types
from unittest import mock

from octoprint.events import Events

import octoprint_SpoolManagerExtended as pluginModule
from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.test.test_ProgressPrintUsage import (
    JOB_EVENT,
    SPOOL_EVENT,
    FakePlugin,
    _ProgressBookingTestCase,
)

SLICED_LENGTH = 200.0


class FakePrinter:
    def __init__(self):
        self.completion = 0.0
        self.path = "rocket.gcode.3mf"

    def get_current_data(self):
        return {"progress": {"completion": self.completion}}

    def is_closed_or_error(self):
        return False

    @property
    def current_job(self):
        return types.SimpleNamespace(storage="printer", path=self.path)


class EventPlugin(FakePlugin):
    on_event = SpoolmanagerPlugin.on_event
    on_print_progress = SpoolmanagerPlugin.on_print_progress
    _beginPrintJob = SpoolmanagerPlugin._beginPrintJob
    _on_printJobStarted = SpoolmanagerPlugin._on_printJobStarted
    _startReadingToolRuns = SpoolmanagerPlugin._startReadingToolRuns
    _readToolRuns = SpoolmanagerPlugin._readToolRuns
    _openJobFile = SpoolmanagerPlugin._openJobFile
    _on_printJobFinished = SpoolmanagerPlugin._on_printJobFinished
    _notePrinterState = SpoolmanagerPlugin._notePrinterState
    _endedBeforePrinting = SpoolmanagerPlugin._endedBeforePrinting
    _noteStartedFile = SpoolmanagerPlugin._noteStartedFile
    _isRunningPrintJobStartedAgain = SpoolmanagerPlugin._isRunningPrintJobStartedAgain
    PRINTING_STATES = SpoolmanagerPlugin.PRINTING_STATES
    SECOND_START_SECONDS = SpoolmanagerPlugin.SECOND_START_SECONDS
    UNKNOWN_FILE = SpoolmanagerPlugin.UNKNOWN_FILE
    _printerCompletion = SpoolmanagerPlugin._printerCompletion
    _jobEndProgress = SpoolmanagerPlugin._jobEndProgress
    _jobEndFilePosition = SpoolmanagerPlugin._jobEndFilePosition
    _logShortJobEnd = SpoolmanagerPlugin._logShortJobEnd
    _isMoonrakerConnection = SpoolmanagerPlugin._isMoonrakerConnection
    _getCurrentJobFileLocation = SpoolmanagerPlugin._getCurrentJobFileLocation

    def __init__(self, spools):
        super().__init__(spools, {"tool0": {"length": SLICED_LENGTH}}, None)
        self._printer = FakePrinter()
        self._printJobRunning = False
        self._printerWasIdle = False
        self._printerPaused = False
        self._pausedProgress = None
        self._jobFilePath = None
        self._jobHasPrinted = False
        self._printerState = None
        self._startedOnIdlePrinter = False
        self._isProgressOutdated = False
        self._countedPrint = None
        self._printerFileFilamentCache = {}
        self.alreadyCanceled = False
        self._lastSdStatusReport = (None, None)
        self.myFilamentOdometer.start_count = lambda: None
        self._evaluateRequiredWeight = lambda *arguments: {}
        self.clear_temp_offsets = lambda: None


class TestPauseByPrinterState(_ProgressBookingTestCase):
    def setUp(self):
        super().setUp()
        self.now = 1000000.0
        clock = mock.patch.object(pluginModule.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.spool = self._spool()
        self.plugin = EventPlugin([self.spool])
        self.plugin._databaseManager = self.databaseManager

    def _fire(self, event, secondsLater=0, **payload):
        self.now += secondsLater
        self.plugin.on_event(event, payload)

    def _state(self, stateId, secondsLater=0):
        self._fire(Events.PRINTER_STATE_CHANGED, secondsLater, state_id=stateId)

    def _start(self):
        self._fire(Events.PRINT_STARTED)
        self._state("STARTING")
        startedAt = self.now
        self._state("PRINTING", 300)
        return startedAt

    def _report(self):
        reports = self.plugin.events(JOB_EVENT)
        self.assertEqual(len(reports), 1)
        return reports[0]

    def _assertStartedAt(self, startedAt):
        reported = datetime.datetime.fromisoformat(
            self._report()["job"]["printStartDateTime"]
        )
        self.assertEqual(reported, datetime.datetime.fromtimestamp(startedAt))

    def test_aResumeReportedAsStartKeepsTheJob(self):
        startedAt = self._start()
        self._state("PAUSED", 60)
        self._fire(Events.PRINT_STARTED, 120)
        self._state("STARTING")
        self._state("PRINTING")
        self._fire(Events.PRINT_DONE, 60)
        self._state("OPERATIONAL")

        self._assertStartedAt(startedAt)
        self.assertEqual(self.spool.usedLength, SLICED_LENGTH)
        self.assertEqual(len(self.plugin.events(SPOOL_EVENT)), 1)

    def test_everyEventTwiceKeepsTheJob(self):
        # seen on an A1 mini while a lost connection lingered beside the new one
        startedAt = self._start()
        self._state("PAUSED", 60)
        self._state("PAUSED")
        self.now += 120
        for _ in range(2):
            self._fire(Events.PRINT_STARTED)
            self._state("STARTING")
        self._state("PRINTING")
        self._fire(Events.PRINT_DONE, 60)

        self._assertStartedAt(startedAt)
        self.assertEqual(self.spool.usedLength, SLICED_LENGTH)

    def test_aPrintStartedAtThePrinterIsNotItsOwnSuccessor(self):
        # the connector does not know the file yet when it reports the start
        self.plugin._printer.path = "???"
        startedAt = self._start()
        self.plugin._printer.path = "rocket.gcode.3mf"
        self._state("PAUSED", 60)
        self._fire(Events.PRINT_STARTED, 4)
        self._state("PRINTING")
        self._fire(Events.PRINT_DONE, 600)

        self._assertStartedAt(startedAt)
        self.assertEqual(self._report()["job"]["path"], "rocket.gcode.3mf")

    def test_everyOtherStartIsANewJob(self):
        # the Bambu dialog for the print options: idle, then started again
        self._fire(Events.PRINT_STARTED)
        self._state("OPERATIONAL", 5)
        startedAt = self._start()
        self._fire(Events.PRINT_DONE, 60)

        self._assertStartedAt(startedAt)

    def test_aStartWithAnotherFileWhilePausedIsANewJob(self):
        self._start()
        self._state("PAUSED", 60)
        self.plugin._printer.path = "other.gcode.3mf"
        self.now += 60
        self._fire(Events.PRINT_STARTED)
        startedAt = self.now
        self._fire(Events.PRINT_DONE, 600)

        self._assertStartedAt(startedAt)
        self.assertEqual(self._report()["job"]["path"], "other.gcode.3mf")

    def test_theProgressOfThePauseSurvivesALostConnection(self):
        self._start()
        self.plugin._printer.completion = 45.0
        self._state("PAUSED", 60)
        self._state("CLOSED", 60)
        # the connector does not tell the progress of a print that is paused by now
        self.plugin._printer.completion = None
        for stateId in ("CONNECTING", "OPERATIONAL", "PAUSED"):
            self._state(stateId, 60)
        self._state("OPERATIONAL", 60)

        self.assertEqual(self._report()["printStatus"], "canceled")
        self.assertAlmostEqual(self.spool.usedLength, SLICED_LENGTH * 0.45)

    def test_theProgressOfAPauseIsNotThatOfTheNextPrint(self):
        self._start()
        self.plugin._printer.completion = 45.0
        self._state("PAUSED", 60)
        self.plugin._printer.completion = None
        self._state("PRINTING", 60)
        self._fire(Events.PRINT_DONE, 60)
        self._state("OPERATIONAL")
        self._start()
        self._state("PAUSED", 60)
        self._state("OPERATIONAL", 60)

        self.assertAlmostEqual(self.spool.usedLength, SLICED_LENGTH)

    def test_aCancelDuringAPauseBooksTheProgressOfThePause(self):
        self._start()
        self.plugin._printer.completion = 45.0
        self._state("PAUSED", 60)
        # the printer has dropped the job already
        self.plugin._printer.completion = 0.0
        self._state("OPERATIONAL", 30)

        self.assertEqual(self._report()["printStatus"], "canceled")
        self.assertEqual(self._report()["source"], "progressEstimated")
        self.assertAlmostEqual(self.spool.usedLength, SLICED_LENGTH * 0.45)

        # a late end event, and the printer's next states, book nothing more
        self._fire(Events.PRINT_FAILED)
        self._state("PAUSED")
        self._state("OPERATIONAL")
        self.assertEqual(len(self.plugin.events(JOB_EVENT)), 1)

    def test_aReportedCancelIsBookedOnce(self):
        # a serial printer: the events come as well
        self._start()
        self.plugin._printer.completion = 45.0
        self._state("PAUSED", 60)
        self._state("CANCELLING", 30)
        self._fire(Events.PRINT_CANCELLED, progress=45)
        self._fire(Events.PRINT_FAILED)
        self._state("OPERATIONAL")

        self.assertEqual(self._report()["printStatus"], "canceled")
        self.assertAlmostEqual(self.spool.usedLength, SLICED_LENGTH * 0.45)

    def test_aClockThatStartedAgainDoesNotHideTheJob(self):
        # seen on a serial printer printing from its SD card: a status report that came
        # after the pause made OctoPrint start the print again, with its time at zero
        self._start()
        self._state("PAUSED", 60)
        self._fire(Events.PRINT_STARTED)
        self._state("PRINTING")
        self._state("CANCELLING", 25)
        self._fire(Events.PRINT_CANCELLED, progress=26, time=25.2)

        self.assertEqual(self._report()["printStatus"], "canceled")
        self.assertAlmostEqual(self.spool.usedLength, SLICED_LENGTH * 0.26)

    def test_aShortJobIsStillTakenForAFalseAlarm(self):
        self._fire(Events.PRINT_STARTED)
        self._state("STARTING")
        self._fire(Events.PRINT_CANCELLED, 8, progress=55, time=0.0)

        self.assertEqual(self.spool.usedLength, 0.0)

    def test_theEndOfThePrintBeforeIsNotBookedHoweverLateItComes(self):
        for event, progress in (
            (Events.PRINT_DONE, 100),
            (Events.PRINT_CANCELLED, 60),
            (Events.PRINT_FAILED, 60),
        ):
            for wait in (20, 45, 70, 599):
                with self.subTest(event=event, wait=wait):
                    self.setUp()
                    self._state("OPERATIONAL")
                    self._fire(Events.PRINT_STARTED)
                    self._state("STARTING")
                    self._fire(event, wait, progress=progress, time=0.0)
                    self._state("OPERATIONAL")
                    self.assertEqual(self.spool.usedLength, 0.0)

                    self._start()
                    self._fire(Events.PRINT_DONE, 60, progress=100, time=0.0)
                    self.assertEqual(self.spool.usedLength, SLICED_LENGTH)

    def test_aCancelWhileThePrinterPreparesBooksNothing(self):
        # the printer's progress may still be the one of the print before
        self._state("OPERATIONAL")
        self._fire(Events.PRINT_STARTED)
        self._state("STARTING")
        self.plugin._printer.completion = 45.0
        self._state("PAUSED", 90)
        self._state("OPERATIONAL", 30)

        self.assertEqual(self._report()["printStatus"], "canceled")
        self.assertEqual(self.spool.usedLength, 0.0)

    def test_aPrintThatMayHavePrintedIsBooked(self):
        for name, before, wait in (
            # the connection came back while the print was running
            ("reconnected", ["CONNECTING"], 90),
            # a serial or Klipper printer changes its state before it reports the start
            ("other connectors", ["OPERATIONAL", "STARTING"], 90),
            # a connector that never says that the printer prints
            ("state never told", ["OPERATIONAL"], 600),
        ):
            with self.subTest(name):
                self.setUp()
                for stateId in before:
                    self._state(stateId)
                self._fire(Events.PRINT_STARTED)
                self._state("STARTING")
                self._fire(Events.PRINT_DONE, wait, progress=100, time=0.0)

                self.assertEqual(self.spool.usedLength, SLICED_LENGTH)

    def test_aPrintThatGoesOnAfterAPauseHasPrinted(self):
        self._state("OPERATIONAL")
        self._start()
        self._state("PAUSED", 60)
        self._fire(Events.PRINT_STARTED, 20)
        self._state("STARTING")
        self._fire(Events.PRINT_CANCELLED, 20, progress=45, time=0.0)

        self.assertAlmostEqual(self.spool.usedLength, SLICED_LENGTH * 0.45)

    def test_aPauseWithoutAJobBooksNothing(self):
        self._state("PAUSED")
        self._state("OPERATIONAL")
        self._state(None)

        self.assertEqual(self.plugin.events(JOB_EVENT), [])
