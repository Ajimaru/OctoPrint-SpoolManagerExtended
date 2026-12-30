"""Tests for a print whose connection is lost while the printer goes on.

OctoPrint reports such a print as failed, and with its progress as a fraction instead of a
percentage: the plugin booked a hundredth of what was printed, or nothing if only the
printer has the file. Once the connection is back, the print is reported like a new one,
and its end tells the usage of all of it. What was booked at the loss must not be booked
once more, unless the printer has started the file again in the meantime.

The events are those of the real connectors at simulated printers.
"""

import logging
import os
import tempfile
import unittest
from datetime import datetime
from unittest import mock

from octoprint.events import Events

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.InterruptedPrint import InterruptedPrint
from octoprint_SpoolManagerExtended.test.test_PauseByPrinterState import (
    EventPlugin,
    FakePrinter,
)
from octoprint_SpoolManagerExtended.test.test_PrintStartedAtPrinter import (
    MINUTE,
    _PrinterTestCase,
)
from octoprint_SpoolManagerExtended.test.test_ProgressPrintUsage import JOB_EVENT

SLICED_LENGTHS = [200.0, 100.0]
UNKNOWN = "???"
# what the Bambu connector has until it has listed the printer's files
INTERNAL = "/data/Metadata/plate_1.gcode"


class LosablePrinter(FakePrinter):
    isConnected = True

    def is_closed_or_error(self):
        return not self.isConnected

    @property
    def current_job(self):
        return super().current_job if self.isConnected else None


class Moonraker:
    # what Klipper tells of its print, as long as there is a connection
    def __init__(self, printer):
        self.printer = printer
        self.printStats = {}

    def _getConnectorParams(self):
        if not self.printer.isConnected:
            return None
        return {"host": "printer.invalid", "port": 7125}

    def _httpGet(self, *arguments, **keywords):
        return {"result": {"status": {"print_stats": self.printStats}}}


class LosablePlugin(EventPlugin):
    _noteSelectedFile = SpoolmanagerPlugin._noteSelectedFile
    _readingFilamentMetaData = SpoolmanagerPlugin._readingFilamentMetaData
    _uploadAnalysisStillRunning = SpoolmanagerPlugin._uploadAnalysisStillRunning

    def __init__(self, spools):
        super().__init__(spools)
        self._printer = LosablePrinter()
        self.unreadablePaths = [UNKNOWN, INTERNAL]
        self.slicedFilament = {
            f"tool{index}": {"length": length}
            for index, length in enumerate(SLICED_LENGTHS)
        }
        # that of a file of the same name in OctoPrint's uploads
        self.uploadedFilament = None

    def _getFilamentMetaData(self, origin, path, plate=1):
        if self._printer.isConnected and path not in self.unreadablePaths:
            return self.slicedFilament
        return self.uploadedFilament

    def _on_file_selectionChanged(self, payload):
        self._readingFilamentMetaData()


class _LostConnectionTestCase(_PrinterTestCase):
    path = "stand.gcode"

    def _connect(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.spools = [self._spool(), self._spool()]
        self._startOctoPrint()

    def _startOctoPrint(self):
        self.plugin = LosablePlugin(self.spools)
        self.plugin._databaseManager = self.databaseManager
        self.plugin._interruptedPrint = InterruptedPrint(
            logging.getLogger("test.lostConnection"), self.folder
        )
        self.printer = self.plugin._printer
        self._note("CONNECTING", "OPERATIONAL")

    def _select(self, path, **payload):
        self.printer.path = path
        self._fire(Events.FILE_SELECTED, origin="printer", **payload)

    def _progress(self, percent):
        self.now += 10 * MINUTE
        self.plugin.on_print_progress("printer", self.printer.path, percent)

    def _begin(self, isAtPrinter=False):
        """A print that has reached 40 %."""
        self._startAtPrinter() if isAtPrinter else self._startInOctoPrint()
        self._progress(40)

    def _fail(self, percent):
        self.printer.isConnected = False
        self._fire(
            Events.PRINT_FAILED,
            connector=self.connector,
            reason="error",
            progress=percent / 100.0,
            time=0.0,
        )

    def _assertBooked(self, percent):
        for spool, slicedLength in zip(self.spools, SLICED_LENGTHS, strict=True):
            self.assertAlmostEqual(spool.usedLength, slicedLength * percent / 100.0)


class _LostConnectionTests:
    """What holds for every printer that prints by itself."""

    def test_it_is_booked_up_to_there(self):
        for isAtPrinter in (False, True):
            with self.subTest(isAtPrinter=isAtPrinter):
                self._connect()
                self._begin(isAtPrinter)
                self._lose(40)
                self._assertBooked(40)

    def test_a_print_that_goes_on_is_booked_once(self):
        for isAtPrinter in (False, True):
            with self.subTest(isAtPrinter=isAtPrinter):
                self._connect()
                self._begin(isAtPrinter)
                self._lose(40)
                self._comeBack()
                self._progress(60)
                self._finish()
                self._assertBooked(100)

    def test_one_canceled_after_the_return_is_booked_up_to_there(self):
        self._begin()
        self._lose(40)
        self._comeBack()
        self._progress(70)
        self._cancel(70)
        self._assertBooked(70)

    def test_what_is_booked_stays_booked(self):
        # the share of the sliced length is an estimate, and may have been too much
        self._begin()
        self._lose(40)
        self._comeBack()
        self._cancel(39)
        self._assertBooked(40)

    def test_a_connection_lost_again_books_what_was_printed_since(self):
        self._begin()
        self._lose(40)
        self._comeBack()
        self._progress(60)
        self._lose(60)
        self._assertBooked(60)
        self._comeBack()
        self._finish()
        self._assertBooked(100)

    def test_one_lost_again_before_its_progress_is_known_goes_on(self):
        self._begin()
        self._lose(40)
        self._comeBack()
        self._lose(0)
        self._assertBooked(40)
        self._comeBack()
        self._finish()
        self._assertBooked(100)

    def test_one_that_ends_right_after_the_return_is_booked_in_full(self):
        self._begin()
        self._lose(40)
        self._comeBack()
        self.now += 5
        self._finish()
        self._assertBooked(100)

    def test_a_connection_that_comes_and_goes_does_not_make_it_a_short_one(self):
        self._begin()
        for _ in range(2):
            self._lose(40, secondsAway=5)
            self._comeBack()
        self._finish()
        self._assertBooked(100)

    def test_the_same_file_printed_again_is_booked_in_full(self):
        self._begin()
        self._lose(40)
        self._comeBack(startedAt=self.now)
        for percent in (5, 80):
            self._progress(percent)
        self._finish()
        self._assertBooked(140)

    def test_a_second_loss_does_not_hide_that_it_is_printed_again(self):
        self._begin()
        self._lose(40)
        self._comeBack()
        # before the progress was known
        self._lose(0)
        self._comeBack(startedAt=self.now)
        for percent in (5, 80):
            self._progress(percent)
        self._finish()
        self._assertBooked(140)

    def test_another_file_is_booked_in_full(self):
        self._begin()
        self._lose(40)
        self.path = "rocket.gcode"
        self._comeBack(startedAt=self.now)
        self._progress(60)
        self._finish()
        self._assertBooked(140)

    def test_the_print_after_the_one_that_went_on_is_booked_in_full(self):
        self._begin()
        self._lose(40)
        self._comeBack()
        self._finish()
        self._begin()
        self._finish()
        self._assertBooked(200)

    def test_a_restart_of_octoprint_does_not_book_it_twice(self):
        self._begin()
        self._lose(40)
        self._startOctoPrint()
        self._comeBack()
        # OctoPrint reports the progress anew, even if it is the same
        self._progress(40)
        self._finish()
        self._assertBooked(100)
        # and it is over after the next restart as well
        self._startOctoPrint()
        self._begin()
        self._finish()
        self._assertBooked(200)

    def test_after_a_restart_it_may_end_right_after_the_return(self):
        self._begin()
        self._lose(40)
        self._startOctoPrint()
        self._comeBack()
        self._finish()
        self._assertBooked(100)

    def test_after_a_restart_the_same_file_may_be_printed_again(self):
        self._begin()
        self._lose(40)
        self._startOctoPrint()
        self._comeBack(startedAt=self.now)
        for percent in (5, 80):
            self._progress(percent)
        self._finish()
        self._assertBooked(140)

    def test_a_progress_from_before_the_loss_does_not_end_it(self):
        self._begin()
        self._lose(40)
        # another plugin held the report up
        self.plugin.on_print_progress("printer", self.path, 39)
        self._comeBack()
        self._finish()
        self._assertBooked(100)

    def test_a_progress_that_is_faster_than_the_events_counts(self):
        self._begin()
        self._lose(40)
        self.printer.isConnected = True
        # the events of the return still wait
        self.plugin.on_print_progress("printer", self.path, 5)
        self._comeBack(startedAt=self.now)
        self._progress(60)
        self._finish()
        self._assertBooked(140)

    def test_each_part_is_reported_as_a_print_of_its_own(self):
        startedAt = self.now
        self._begin()
        self._lose(40)
        returnedAt = self.now
        self._comeBack()
        self._finish()
        reports = self.plugin.events(JOB_EVENT)
        self.assertEqual(
            [
                [round(tool["usedLength"], 3) for tool in report["tools"]]
                for report in reports
            ],
            [[80.0, 40.0], [120.0, 60.0]],
        )
        self.assertEqual(
            [report["job"]["printStartDateTime"] for report in reports],
            [datetime.fromtimestamp(at).isoformat() for at in (startedAt, returnedAt)],
        )
        self.assertEqual({report["job"]["path"] for report in reports}, {self.path})

    def test_a_print_that_failed_otherwise_is_over(self):
        self._begin()
        self._fire(Events.PRINT_FAILED, progress=40, reason="cancelled")
        self._note("OPERATIONAL")
        self._assertBooked(40)
        self._begin()
        self._finish()
        self._assertBooked(140)

    def test_a_file_of_that_name_in_octoprint_does_not_count(self):
        # it may be another version, or another plate of the project
        self.plugin.uploadedFilament = {"tool0": {"length": 5000.0}}
        self._begin()
        self._lose(40)
        self._assertBooked(40)

    def test_it_counts_if_nothing_else_was_read(self):
        self.plugin.unreadablePaths.append(self.path)
        self._begin()
        self.plugin._lastSlicedLengths = ("rocket.gcode", [5000.0])
        # once OctoPrint has analyzed it
        self.plugin.uploadedFilament = self.plugin.slicedFilament
        self._lose(40)
        self._assertBooked(40)

    def test_only_what_a_spool_got_counts_as_booked(self):
        self._begin()
        [first, second] = self.spools
        self.plugin._selectedSpools = [first, None]
        self._lose(40)
        self.assertEqual(second.usedLength, 0.0)
        self.plugin._selectedSpools = [first, second]
        self._comeBack()
        self._finish()
        self._assertBooked(100)


class TestLostConnectionToABambuPrinter(_LostConnectionTests, _LostConnectionTestCase):
    path = "stand.gcode.3mf"
    connector = "bambu"

    def _startInOctoPrint(self):
        self._select(self.path, owner="demo")
        self._fire(Events.PRINT_STARTED)
        self._note("STARTING", "OPERATIONAL")
        self._fire(Events.PRINT_STARTED)
        self._note("STARTING", "PRINTING")

    def _startAtPrinter(self):
        self._select(UNKNOWN)
        self._fire(Events.PRINT_STARTED)
        self._note("STARTING")
        self._select(self.path)
        self._note("PRINTING")

    def _lose(self, percent, secondsAway=10 * MINUTE):
        self._fail(percent)
        self._fire(Events.FILE_DESELECTED)
        self._note("CLOSED")
        self.now += secondsAway

    def _comeBack(self, startedAt=None, names=()):
        self.printer.isConnected = True
        self._note("CONNECTING", "OPERATIONAL")
        for path in (UNKNOWN, *names, self.path):
            self._select(path)
            self._fire(Events.PRINT_STARTED)
            self._note("PRINTING")

    def _finish(self):
        for _ in range(2):
            self._fire(Events.PRINT_DONE, time=0.0)
        self._note("OPERATIONAL")

    def _cancel(self, percent):
        self._note("CANCELLING")
        self._fire(Events.PRINT_CANCELLED, progress=percent, time=0.0)
        self._fire(Events.PRINT_FAILED, progress=percent, time=0.0, reason="cancelled")
        self._note("OPERATIONAL")

    def test_the_end_of_the_print_before_does_not_end_it(self):
        self._begin()
        self._lose(40)
        self.printer.isConnected = True
        self._note("CONNECTING", "OPERATIONAL")
        self._select(self.path)
        self._fire(Events.PRINT_STARTED)
        self._note("STARTING")
        self._fire(Events.PRINT_DONE, time=0.0)
        self._assertBooked(40)
        self._fire(Events.PRINT_STARTED)
        self._note("PRINTING")
        self._progress(60)
        self._finish()
        self._assertBooked(100)

    def _comeBackWithoutPrint(self, path):
        # the old connection lingers beside the new one, and still has the print
        self.printer.isConnected = True
        self._note("CONNECTING", "OPERATIONAL")
        self._select(path)
        self._fire(Events.PRINT_STARTED)
        self._note("PRINTING")

    def _startAfterACompletePrint(self):
        # the printer still tells that the print before is complete
        self._select(self.path, owner="demo")
        self._fire(Events.PRINT_STARTED)
        self._note("STARTING")
        self._fire(Events.PRINT_DONE, time=0.0)
        self._note("OPERATIONAL")
        booked = [spool.usedLength for spool in self.spools]
        self._fire(Events.PRINT_STARTED)
        self._note("STARTING", "PRINTING")
        return booked

    def test_it_is_over_once_the_printer_has_another_file(self):
        for wait in (5, 10 * MINUTE):
            with self.subTest(wait=wait):
                self._connect()
                self._begin()
                self._lose(40)
                self._comeBackWithoutPrint("rocket.gcode.3mf")
                self.now += wait
                self.assertEqual(self._startAfterACompletePrint(), [80.0, 40.0])
                self._progress(60)
                self._finish()
                self._assertBooked(140)

    def test_an_end_that_is_told_with_the_next_start_books_the_rest(self):
        for wait in (5, 10 * MINUTE):
            with self.subTest(wait=wait):
                self._connect()
                self._begin()
                self._lose(40)
                self._comeBackWithoutPrint(self.path)
                self.now += wait
                self.assertEqual(self._startAfterACompletePrint(), SLICED_LENGTHS)
                self._progress(60)
                self._finish()
                self._assertBooked(200)

    def test_one_lost_again_before_its_file_is_known_goes_on(self):
        self._begin()
        self._lose(40)
        self.printer.isConnected = True
        self._note("CONNECTING", "OPERATIONAL")
        self._select(UNKNOWN)
        self._fire(Events.PRINT_STARTED)
        self._note("PRINTING")
        self._lose(0)
        self._comeBack()
        self._finish()
        self._assertBooked(100)

    def test_a_file_in_a_folder_is_the_same_without_it(self):
        self.path = "parts/stand.gcode.3mf"
        self._begin()
        # once it prints, the connector leaves the folder out
        self.path = "stand.gcode.3mf"
        self._select(self.path)
        self._lose(40)
        self._assertBooked(40)
        self.assertEqual(self._lastReportedPath(), "parts/stand.gcode.3mf")
        self._comeBack()
        self._finish()
        self._assertBooked(100)

    def _beginUnderAnotherName(self):
        self._begin()
        self._finish()
        # the connector still has the name of the print before
        self._fire(Events.PRINT_STARTED)
        self._note("STARTING")
        self.path = "rocket.gcode.3mf"
        self._select(self.path)
        self._note("PRINTING")
        self._progress(40)

    def _lastReportedPath(self):
        return self.plugin.events(JOB_EVENT)[-1]["job"]["path"]

    def test_the_file_of_a_print_started_under_another_name_is_taken(self):
        self._beginUnderAnotherName()
        self._lose(40)
        self.assertEqual(self._lastReportedPath(), "rocket.gcode.3mf")
        self._assertBooked(140)

    def test_no_file_is_booked_by_the_length_of_another_one(self):
        self.plugin.unreadablePaths.append("rocket.gcode.3mf")
        self._beginUnderAnotherName()
        self._lose(40)
        self._assertBooked(100)

    def test_a_printer_whose_files_are_not_listed_yet_has_no_other_file(self):
        self._begin()
        self._lose(40)
        self._comeBack(names=[INTERNAL])
        self._progress(60)
        self._finish()
        self._assertBooked(100)

    def test_the_file_stays_known(self):
        # a connection that lingers, or a listing that failed
        for name in (UNKNOWN, INTERNAL, None):
            with self.subTest(name=name):
                self._connect()
                self._begin()
                self._select(name)
                self._lose(40)
                self.assertEqual(self._lastReportedPath(), self.path)
                self._assertBooked(40)

    def test_the_plate_may_be_known_after_the_start(self):
        self._begin()
        self.plugin.slicedFilament = {
            f"tool{index}": {"length": length / 2}
            for index, length in enumerate(SLICED_LENGTHS)
        }
        self._cancel(40)
        self._assertBooked(20)

    def test_a_file_that_cannot_be_read_at_the_end_counts_as_read_before(self):
        self._begin()
        self.plugin.unreadablePaths.append(self.path)
        self._cancel(40)
        self._assertBooked(40)

    def test_a_file_that_is_only_selected_is_not_the_one_printed_last(self):
        # by a user or by the connector
        for payload in ({"owner": "demo"}, {}):
            with self.subTest(payload=payload):
                self._connect()
                self._begin()
                self._finish()
                self._select("rocket.gcode.3mf", **payload)
                self.printer.path = None
                self.assertEqual(
                    self.plugin._printJobFileLocation(), ("printer", self.path)
                )


class TestLostConnectionToAKlipperPrinter(_LostConnectionTests, _LostConnectionTestCase):
    connector = "moonraker"

    def _startOctoPrint(self):
        super()._startOctoPrint()
        self.plugin._u1RfidManager = Moonraker(self.printer)

    def _startInOctoPrint(self):
        self.klipperStartedAt = self.now
        self._select(self.path, owner="demo")
        self._note("STARTING")
        self._fire(Events.PRINT_STARTED)
        self._note("PRINTING")

    def _startAtPrinter(self):
        self.klipperStartedAt = self.now
        self._select(self.path)
        self._note("PRINTING")

    def _lose(self, percent, secondsAway=10 * MINUTE):
        self.printer.isConnected = False
        self._fire(Events.FILE_DESELECTED)
        self._note("CLOSED_WITH_ERROR")
        self._fail(percent)
        self.now += secondsAway

    def _comeBack(self, startedAt=None):
        self.klipperStartedAt = startedAt or self.klipperStartedAt
        self._tell("printing", 0)
        self.printer.isConnected = True
        self._note("CONNECTING", "OPERATIONAL")
        self._select(self.path)
        self._note("PRINTING")
        # what the connector has until Klipper tells the progress
        self.plugin.on_print_progress("printer", self.path, 0)

    def _comeBackToTheIdlePrinter(self):
        self._tell("standby", 0)
        self.printer.isConnected = True
        self._note("CONNECTING", "OPERATIONAL")
        self.now += MINUTE

    def _tell(self, state, percent):
        self.plugin._u1RfidManager.printStats = {
            "filename": self.path,
            "state": state,
            "filament_used": sum(SLICED_LENGTHS) * percent / 100.0,
            "total_duration": self.now - self.klipperStartedAt,
        }

    def _stop(self, state, percent):
        self._tell(state, percent)
        # until the event is handled
        self.now += 1

    def _finish(self, counted=100):
        self._stop("complete", counted)
        self._note("FINISHING")
        self._fire(Events.PRINT_DONE)
        self._note("OPERATIONAL")

    def _cancel(self, percent):
        self._stop("cancelled", percent)
        self._note("CANCELLING")
        self._fire(Events.PRINT_CANCELLED, progress=percent)
        self._fire(Events.PRINT_FAILED, progress=percent, reason="cancelled")
        self._note("OPERATIONAL")

    def test_the_same_file_is_known_by_the_start_klipper_tells(self):
        # the print has got further than the one before when the connection is back
        for isRestarted in (False, True):
            with self.subTest(isRestarted=isRestarted):
                self._connect()
                self._begin()
                self._lose(40)
                if isRestarted:
                    self._startOctoPrint()
                self._comeBack(startedAt=self.now)
                self._progress(60)
                self._finish()
                self._assertBooked(140)

    def test_a_small_file_is_known_by_the_start_klipper_tells(self):
        # its first progress is higher than that of the print before
        self._begin()
        self._lose(40)
        self._comeBackToTheIdlePrinter()
        self._startInOctoPrint()
        self._progress(60)
        self._finish()
        self._assertBooked(140)

    def test_another_loss_does_not_hide_that_start(self):
        self._begin()
        self._lose(40)
        self._comeBack(startedAt=self.now)
        self._progress(70)
        self._lose(70)
        self._assertBooked(110)
        self._comeBack()
        self._finish()
        self._assertBooked(140)

    def test_another_loss_before_its_progress_is_known_does_not_either(self):
        self._begin()
        self._lose(40)
        self._comeBackToTheIdlePrinter()
        self._startInOctoPrint()
        self.now += 5 * MINUTE
        self._lose(0)
        self._comeBack()
        self._progress(60)
        self._finish()
        self._assertBooked(140)

    def test_klipper_is_only_asked_at_a_start_if_a_print_was_lost(self):
        # the answer may take a while, and the other events wait for it
        requests = []
        self.plugin._u1RfidManager._httpGet = lambda *request: requests.append(request)
        self._startAtPrinter()
        self.assertEqual(requests, [])

    def test_klipper_may_not_answer_at_the_return(self):
        self._begin()
        self._lose(40)
        moonraker = self.plugin._u1RfidManager
        for answer in (None, {"error": {"code": 503}}, {"result": {"status": {}}}):
            with mock.patch.object(moonraker, "_httpGet", return_value=answer):
                self._comeBack()
            self._lose(0)
        self._comeBack()
        self._finish()
        self._assertBooked(100)

    def _heatUpAfterACompletePrint(self):
        # Started at the printer. The connector has the progress of the print before until
        # Klipper tells one, and that is when the file goes on after its start macro.
        self._begin()
        self._finish()
        self._startAtPrinter()
        self.now += 5 * MINUTE
        # the macro has begun to extrude: the time of the print is told, and with it...
        self.plugin.on_print_progress("printer", self.path, 100)

    def test_a_print_lost_while_it_heats_up_is_booked_once(self):
        self._heatUpAfterACompletePrint()
        self._lose(100)
        self._assertBooked(100)
        self._comeBack()
        for percent in (1, 60):
            self._progress(percent)
        self._finish()
        self._assertBooked(200)

    def test_a_print_canceled_while_it_heats_up_is_not_booked(self):
        self._heatUpAfterACompletePrint()
        self.plugin._u1RfidManager._httpGet = lambda *arguments, **keywords: None
        self._cancel(100)
        self._assertBooked(100)

    def test_a_pause_after_the_return_does_not_end_it(self):
        self._begin()
        self._lose(40)
        self._comeBack()
        self._note("PAUSING")
        self._fire(Events.PRINT_PAUSED, progress=50)
        self._note("PAUSED", "RESUMING", "PRINTING")
        self._finish()
        self._assertBooked(100)

    def test_a_count_that_began_after_the_loss_is_booked_in_full(self):
        # the printer was without power and goes on where it was, but counts from there
        self._begin()
        self._lose(40)
        self._comeBack(startedAt=self.now)
        self._progress(60)
        self._finish(counted=60)
        self._assertBooked(100)

    def test_without_a_count_the_sliced_length_is_booked_once(self):
        self._begin()
        self._lose(40)
        self._comeBack()
        self.plugin._u1RfidManager._httpGet = lambda *arguments, **keywords: None
        self._fire(Events.PRINT_DONE)
        self._assertBooked(100)

    def test_a_file_of_octoprint_is_known_by_its_name_at_the_printer(self):
        self._begin()
        self._lose(40)
        self.path = ".octoprint/stand.gcode"
        self._comeBack()
        self._finish()
        self._assertBooked(100)


class TestLostConnectionToASerialPrinter(_LostConnectionTestCase):
    # It prints from its SD card. OctoPrint does not notice if it goes on with that.
    connector = "serial"

    def test_what_is_counted_is_not_of_the_print_that_was_lost(self):
        # that was one at another printer, and this one is sent line by line
        self.plugin._interruptedPrint.keep(self.path, 0.0, self.now, {0: 80.0, 1: 40.0})
        self._startInOctoPrint()
        self.plugin.myFilamentOdometer.getExtrusionAmount = lambda: [50.0, 100.0]
        self._fire(Events.PRINT_DONE)
        self.assertEqual([spool.usedLength for spool in self.spools], [50.0, 100.0])

    def _startInOctoPrint(self):
        self._select(self.path, owner="demo")
        self._fire(Events.PRINT_STARTED)
        self._note("STARTING", "PRINTING")

    def test_the_same_file_printed_again_is_booked_in_full(self):
        self._begin()
        self._fail(40)
        self._note("CLOSED")
        self._assertBooked(40)
        self.printer.isConnected = True
        self._note("CONNECTING", "OPERATIONAL")
        self._startInOctoPrint()
        # a small file: the first position reported is behind that of the loss
        self._progress(60)
        self._fire(Events.PRINT_DONE)
        self._note("OPERATIONAL")
        self._assertBooked(140)


class TestInterruptedPrint(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.storePath = os.path.join(self.folder, InterruptedPrint.STORE_FILE_NAME)

    def _new(self, folder=None):
        return InterruptedPrint(
            logging.getLogger("test.interruptedPrint"), folder or self.folder
        )

    def _kept(self, folder=None):
        interruptedPrint = self._new(folder)
        interruptedPrint.keep("stand.gcode", 0.4, 1000.0, {1: 80.0})
        return interruptedPrint

    def test_a_print_without_a_booking_is_not_kept(self):
        interruptedPrint = self._new()
        interruptedPrint.keep("stand.gcode", 0.4, 1000.0, {0: 0.0})
        self.assertIsNone(interruptedPrint.path)
        self.assertEqual(os.listdir(self.folder), [])

    def test_a_print_of_unknown_progress_is_kept(self):
        interruptedPrint = self._new()
        interruptedPrint.keep("stand.gcode", None, 1000.0, {1: 80.0})
        self.assertEqual(interruptedPrint.bookedLength(1), 80.0)

    def test_the_file_is_gone_with_the_print(self):
        self._kept().forget()
        self.assertEqual(os.listdir(self.folder), [])
        self.assertEqual(self._new().bookedLength(1), 0.0)

    def test_a_print_of_an_unknown_file_can_be_forgotten(self):
        interruptedPrint = self._new()
        interruptedPrint.keep(None, 0.4, 1000.0, {1: 80.0})
        interruptedPrint.forget()
        self.assertEqual(interruptedPrint.bookedLength(1), 0.0)

    def test_a_file_that_cannot_be_read_is_no_print(self):
        for content in ("", "[]", "{}", '{"bookedLengths": {"0": 80.0}}'):
            with self.subTest(content=content):
                with open(self.storePath, "w", encoding="utf-8") as storeFile:
                    storeFile.write(content)
                with self.assertLogs("test.interruptedPrint", "ERROR"):
                    interruptedPrint = self._new()
                self.assertIsNone(interruptedPrint.path)
                self.assertEqual(interruptedPrint.bookedLength(0), 0.0)

    def test_without_a_file_it_is_kept_until_octoprint_is_restarted(self):
        with self.assertLogs("test.interruptedPrint", "ERROR"):
            interruptedPrint = self._kept(os.path.join(self.folder, "missing"))
        self.assertEqual(interruptedPrint.bookedLength(1), 80.0)
