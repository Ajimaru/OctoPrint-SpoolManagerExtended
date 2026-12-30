# Tests for finding a job's file on the printer. The Bambu connector names a job by its
# file only: a print started from a folder loses that folder once it runs, and the last
# job is still named at its old place after its file was moved. Its listing of the files
# may be older than a file the slicer has just sent.
#
# Run with:  .venv/bin/python -m pytest
# octoprint_SpoolManagerExtended/test/test_PrinterFileLookup.py

import ftplib
import io
import threading
import types
import zipfile
from unittest import mock

from octoprint.events import Events

import octoprint_SpoolManagerExtended as pluginModule
from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.test.test_PauseByPrinterState import EventPlugin
from octoprint_SpoolManagerExtended.test.test_ProgressPrintUsage import (
    JOB_EVENT,
    _ProgressBookingTestCase,
)

NAME = "box.gcode.3mf"
IN_FOLDER = "archive/" + NAME
OTHER_NAME = "lid.gcode.3mf"

SLICE_INFO = (
    '<config><plate><metadata key="index" value="1"/>'
    '<filament id="1" used_m="%s"/></plate></config>'
)


class FakeStorage:
    """The printer's files: by path, how many meters of filament each takes."""

    storage_capabilities = None

    def __init__(self):
        self.files = {}
        self.listing = {}
        self.downloads = []
        self.error = None

    def put(self, path, meters, date=100, isListed=True):
        self.files[path] = meters
        if isListed:
            self.listing[path] = (date, meters)

    def move(self, path, newPath):
        self.files[newPath] = self.files.pop(path)
        self.listing[newPath] = self.listing.pop(path)

    def remove(self, path):
        del self.files[path], self.listing[path]

    def get_printer_files(self):
        return [
            types.SimpleNamespace(path=path, date=date, size=size)
            for path, (date, size) in self.listing.items()
        ]

    def get_printer_file(self, path):
        files = {file.path: file for file in self.get_printer_files()}
        return files.get(path)

    def download_printer_file(self, path):
        self.downloads.append(path)
        try:
            if self.error is not None:
                raise self.error
            if path not in self.files:
                raise ftplib.error_perm("550 ")
        except Exception as error:
            raise RuntimeError("There was an error downloading file") from error
        if not path.endswith(".3mf"):
            usage = "; filament used [mm] = %s\n" % (self.files[path] * 1000)
            return io.BytesIO(usage.encode())
        container = io.BytesIO()
        with zipfile.ZipFile(container, "w") as archive:
            archive.writestr("Metadata/slice_info.config", SLICE_INFO % self.files[path])
        return container


class LookupPlugin(EventPlugin):
    _readingFilamentMetaData = SpoolmanagerPlugin._readingFilamentMetaData
    _getFilamentMetaData = SpoolmanagerPlugin._getFilamentMetaData
    _getFilamentFromPrinterFile = SpoolmanagerPlugin._getFilamentFromPrinterFile
    _readPrinterFileFilament = SpoolmanagerPlugin._readPrinterFileFilament
    _printerFileLock = SpoolmanagerPlugin._printerFileLock
    _resolvePrinterFilePath = SpoolmanagerPlugin._resolvePrinterFilePath
    _notePrinterFile = SpoolmanagerPlugin._notePrinterFile
    _noteSelectedFile = SpoolmanagerPlugin._noteSelectedFile
    _on_file_selectionChanged = SpoolmanagerPlugin._on_file_selectionChanged
    _uploadAnalysisStillRunning = SpoolmanagerPlugin._uploadAnalysisStillRunning
    _is3mfWithoutSliceData = SpoolmanagerPlugin._is3mfWithoutSliceData
    _parseFilamentLengthsFromBambu3mf = (
        SpoolmanagerPlugin._parseFilamentLengthsFromBambu3mf
    )
    _parseFilamentLengthsFromGcodeComments = (
        SpoolmanagerPlugin._parseFilamentLengthsFromGcodeComments
    )
    _parseFilamentCommentValues = SpoolmanagerPlugin._parseFilamentCommentValues
    _streamLength = SpoolmanagerPlugin._streamLength
    FILAMENT_USED_MM_PATTERN = SpoolmanagerPlugin.FILAMENT_USED_MM_PATTERN
    FILAMENT_USED_CM3_PATTERN = SpoolmanagerPlugin.FILAMENT_USED_CM3_PATTERN

    def __init__(self, spools, storage):
        super().__init__(spools)
        self._printer._connection = storage
        self._file_manager = types.SimpleNamespace(get_metadata=lambda *arguments: None)
        self._printerFileLocks = {}
        self._printerFileLocksGuard = threading.Lock()
        self._unslicedJobFile = None
        self._missingJobFile = None
        self._lastPrinterFileNote = None

    def _getFilamentFromMoonraker(self, path):
        return None

    def checkRemainingFilament(self):
        self._readingFilamentMetaData()


class TestPrinterFileLookup(_ProgressBookingTestCase):
    def setUp(self):
        super().setUp()
        self.now = 1800000000.0
        clock = mock.patch.object(pluginModule.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.spool = self._spool()
        self.storage = FakeStorage()
        self.storage.put(OTHER_NAME, 9)
        self._startOctoPrint(OTHER_NAME)

    def _startOctoPrint(self, lastJob):
        self.plugin = LookupPlugin([self.spool], self.storage)
        self.plugin._databaseManager = self.databaseManager
        self._reportJob(lastJob)
        self.storage.downloads = [
            path for path in self.storage.downloads if path != OTHER_NAME
        ]

    def _fire(self, event, secondsLater=0, **payload):
        self.now += secondsLater
        self.plugin.on_event(event, payload)

    def _state(self, stateId, secondsLater=0):
        self._fire(Events.PRINTER_STATE_CHANGED, secondsLater, state_id=stateId)

    def _select(self, path):
        self.plugin._printer.path = path
        self._fire(Events.FILE_SELECTED, origin="printer", path=path, owner="somebody")

    def _reportJob(self, path):
        self.plugin._printer.path = path
        self._fire(Events.FILE_SELECTED, origin="printer", path=path)

    def _reportStart(self, path=None, secondsLater=0):
        path = path or self.plugin._printer.path
        self._fire(Events.PRINT_STARTED, secondsLater, origin="printer", path=path)
        self._state("STARTING")

    def _startFromOctoPrint(self, path, isReportedTwice=True, falseEnd=None, wait=300):
        # as the printer reports it: idle once more, then started again by the name only
        self._select(path)
        self._reportStart()
        self.now += 15
        if falseEnd is not None:
            self._fire(falseEnd, origin="printer", path=path)
        if isReportedTwice:
            self._state("OPERATIONAL")
        self._reportJob(path.rsplit("/", 1)[-1])
        if isReportedTwice:
            self._reportStart()
        self._state("PRINTING", wait)

    def _startAtThePrinter(self, isKnownAtStart=True):
        # the start names the job before, which is mostly no longer current by then
        previousJob = self.plugin._printer.path
        if isKnownAtStart:
            self.plugin._printer.path = NAME
        self._reportStart(previousJob)
        self._reportJob(NAME)
        self._state("PRINTING", 300)

    def _finish(self):
        self._fire(Events.PRINT_DONE, 600)
        self._state("OPERATIONAL")

    def _lookUp(self):
        # what the browser and other plugins ask for, at any time
        self.plugin._readingFilamentMetaData()
        return self.plugin.metaDataFilamentLengths

    def _assertBooked(self, meters):
        self.assertAlmostEqual(self.spool.usedLength, meters * 1000)
        self.spool.usedLength = 0.0

    #################################################################### out of a folder

    def test_aPrintKeepsTheFolderItWasStartedFrom(self):
        self.storage.put(IN_FOLDER, 2)
        for falseEnd in (None, Events.PRINT_DONE, Events.PRINT_CANCELLED):
            with self.subTest(falseEnd=falseEnd):
                self._startFromOctoPrint(IN_FOLDER, falseEnd=falseEnd)
                self._finish()

                self._assertBooked(2)
                self.assertEqual(self._lookUp(), [2000.0])
        self.assertEqual(self.storage.downloads, [IN_FOLDER])

    def test_anotherFileOfThatNameElsewhereIsNotTaken(self):
        self.storage.put(NAME, 1)
        self.storage.put(IN_FOLDER, 2)
        self.storage.put("newer/" + NAME, 3, date=200)

        self._startFromOctoPrint(IN_FOLDER)
        self._finish()
        self._assertBooked(2)

        self._startFromOctoPrint(NAME)
        self._finish()
        self._assertBooked(1)

    def test_aPauseKeepsItAsWell(self):
        self.storage.put(NAME, 1)
        self.storage.put(IN_FOLDER, 2)
        for isReportedTwice in (True, False):
            with self.subTest(isReportedTwice=isReportedTwice):
                self._startFromOctoPrint(IN_FOLDER, isReportedTwice)
                self._state("PAUSED", 60)
                self._reportStart(secondsLater=60)
                self._state("PRINTING")
                self._finish()

                self._assertBooked(2)
                # named as the printer does, so that others find their job
                job = self.plugin.events(JOB_EVENT)[-1]["job"]
                self.assertEqual(job["path"], NAME)

    def test_aPlainGcodeJobIsReportedAsA3mf(self):
        self.storage.put("archive/box.gcode", 2)
        self._select("archive/box.gcode")
        self._reportStart()
        self._reportJob(NAME)
        self._state("PRINTING", 300)
        self._finish()

        self._assertBooked(2)

    def test_theNextPrintOfThatNameIsNotTheSame(self):
        self.storage.put(NAME, 1)
        self.storage.put(IN_FOLDER, 2)

        self._startFromOctoPrint(IN_FOLDER)
        self._finish()
        self._assertBooked(2)
        self._startAtThePrinter()
        self._finish()
        self._assertBooked(1)

        # canceled soon after it printed, and another one started at once
        self._startFromOctoPrint(IN_FOLDER, wait=20)
        self._fire(Events.PRINT_FAILED, 20)
        self._state("OPERATIONAL")
        self._startAtThePrinter()
        self._finish()
        self._assertBooked(1)

        # canceled before it printed, and another one started later
        self._select(IN_FOLDER)
        self._reportStart()
        self._fire(Events.PRINT_CANCELLED, 60)
        self._state("OPERATIONAL")
        self._reportJob(NAME)
        self.now += SpoolmanagerPlugin.SECOND_START_SECONDS
        self._startAtThePrinter()
        self._finish()
        self._assertBooked(1)

    def test_aFileSelectedAnewIsTakenAtOnce(self):
        self.storage.put(NAME, 1)
        self.storage.put(IN_FOLDER, 2)
        self._select(IN_FOLDER)
        self._reportStart()
        self._fire(Events.PRINT_CANCELLED, 10)
        self._state("OPERATIONAL")

        self._select(NAME)
        self.assertEqual(self._lookUp(), [1000.0])
        self._reportStart()
        self._state("PRINTING", 60)
        self._finish()

        self._assertBooked(1)

    ############################################################### started at the printer

    def test_aPrintFromAFolderIsFoundByItsName(self):
        self.storage.put(IN_FOLDER, 2)

        with self.assertNoLogs(self.plugin._logger, level="WARNING"):
            self._startAtThePrinter()
            self.assertEqual(self._lookUp(), [2000.0])
            self._finish()

        self._assertBooked(2)
        # the printer is asked where it says the file is, once
        self.assertEqual(self.storage.downloads, [NAME, IN_FOLDER])

    def test_aFileTheListingDoesNotHaveYetIsTaken(self):
        self.storage.put(IN_FOLDER, 2)
        for isKnownAtStart in (True, False):
            with self.subTest(isKnownAtStart=isKnownAtStart):
                self._startOctoPrint(OTHER_NAME)
                self.storage.downloads.clear()
                for meters in (1, 3):
                    # sent by the slicer, once more after a change
                    self.storage.put(NAME, meters, isListed=False)
                    self._startAtThePrinter(isKnownAtStart)
                    self._finish()

                    self._assertBooked(meters)
                    self.assertEqual(self._lookUp(), [meters * 1000.0])
                # and the older one is not even read
                self.assertEqual(self.storage.downloads, [NAME, NAME])

    def test_itIsReadAtTheStartIfTheJobWasNamedBefore(self):
        # until the start it counts as deleted, and after the end again
        self.storage.put(NAME, 1, isListed=False)
        self._reportJob(NAME)
        self.assertEqual(self.storage.downloads, [])

        self._reportStart()
        self._state("PRINTING", 300)
        self._finish()

        self._assertBooked(1)
        self.assertEqual(self.storage.downloads, [NAME])

    def test_aFailedTransferIsNoReasonToTakeAnotherFile(self):
        self.storage.put(IN_FOLDER, 2)
        self.storage.put(NAME, 1, isListed=False)
        busy, notLoggedIn = ftplib.error_temp("425 "), ftplib.error_perm("530 ")
        for error in (busy, notLoggedIn, TimeoutError()):
            with self.subTest(error=error):
                self._startOctoPrint(OTHER_NAME)
                self.storage.downloads.clear()
                self.storage.error = error
                with self.assertLogs(self.plugin._logger, level="WARNING"):
                    self._startAtThePrinter()
                self.storage.error = None
                self._finish()

                self._assertBooked(0)
                self.assertEqual(self.storage.downloads, [NAME])

    def test_aCallerWaitingForARefusedFileGetsTheOther(self):
        self.storage.put(IN_FOLDER, 2)
        self.plugin._printJobRunning = True
        self.plugin._jobFilePath = NAME
        isWaiting = threading.Event()
        download = self.storage.download_printer_file

        def slowDownload(path):
            isWaiting.wait(5)
            return download(path)

        self.storage.download_printer_file = slowDownload
        results = []
        callers = [
            threading.Thread(
                target=lambda: results.append(
                    self.plugin._getFilamentFromPrinterFile(NAME, 1)
                )
            )
            for _ in range(2)
        ]
        for caller in callers:
            caller.start()
        isWaiting.set()
        for caller in callers:
            caller.join(5)

        self.assertEqual(results, [{"tool0": {"length": 2000.0}}] * 2)
        self.assertEqual(self.storage.downloads, [NAME, IN_FOLDER])

    ################################################################## moved or deleted

    def test_aFileMovedDuringThePrintIsStillBooked(self):
        for newPath in ("elsewhere/" + NAME, None):
            with self.subTest(newPath=newPath):
                self.storage.put(NAME, 1)
                self._startFromOctoPrint(NAME)
                if newPath is None:
                    self.storage.remove(NAME)
                else:
                    self.storage.move(NAME, newPath)
                    self.assertEqual(self._lookUp(), [1000.0])
                self._finish()

                self._assertBooked(1)
                self.assertEqual(self._lookUp(), [1000.0])

    def test_theLastJobIsFoundInAFolder(self):
        self.storage.put("a/" + NAME, 1, date=100)
        self.storage.put("b/" + NAME, 2, date=200)
        self.storage.put("c/" + NAME, 3, date=None)
        self.storage.put("d/" + NAME, 4, date=None)
        self.storage.put("d/big_" + NAME, 5, date=300)
        self._startOctoPrint(NAME)

        with self.assertNoLogs(self.plugin._logger, level="INFO"):
            for _ in range(3):
                self.assertEqual(self._lookUp(), [2000.0])
        self.assertEqual(self.storage.downloads, ["b/" + NAME])

    def test_aFileThatIsGoneIsNotAskedForWhileNothingPrints(self):
        # it is named by a path of the printer's own if no other has a similar name
        self.storage.put("big_" + NAME, 1)
        self.storage.put("archive/plate_1.gcode", 1)
        for path in (NAME, "/data/Metadata/plate_1.gcode"):
            with self.subTest(path=path):
                with self.assertLogs("test.progressusage", level="INFO") as logged:
                    self._startOctoPrint(path)
                    for _ in range(3):
                        self.assertEqual(self._lookUp(), [])
                self.assertEqual(
                    [record.levelname for record in logged.records], ["INFO"]
                )
        self.assertEqual(self.storage.downloads, [])

    def test_aFolderMissingInTheListingProvesNothing(self):
        self.storage.put(".cache/" + NAME, 2, isListed=False)
        self._select(".cache/" + NAME)

        self.assertEqual(self._lookUp(), [2000.0])
