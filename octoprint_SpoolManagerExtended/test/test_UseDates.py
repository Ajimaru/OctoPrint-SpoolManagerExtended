"""Tests for the first and the last use of a spool.

Both are dates of filament that was booked on the spool. They used to be set without any:
the first use at the start of a print, for every tool up to the last one in the filament
data of the file, and for none if the file had no such data. The last use came with every
booking, even one of nothing.
"""

import itertools
from datetime import datetime
from unittest import mock

from octoprint.events import Events

import octoprint_SpoolManagerExtended as pluginModule
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel
from octoprint_SpoolManagerExtended.test.test_CountFromFirstLine import (
    FILE_TAGS,
    SerialPlugin,
)
from octoprint_SpoolManagerExtended.test.test_PauseByPrinterState import EventPlugin
from octoprint_SpoolManagerExtended.test.test_ProgressPrintUsage import (
    JOB_PATH,
    OnMoonraker,
    _ProgressBookingTestCase,
)

START = 1_700_000_000.0
MINUTE = 60.0


class _UseDatesTestCase(_ProgressBookingTestCase):
    # The clock of the prints stands still in 2023 unless a test moves it. The last use is
    # the time of the booking, which is the real one.
    pluginClass = None

    def setUp(self):
        super().setUp()
        self.now = START
        self.testStartedAt = datetime.now()
        clock = mock.patch.object(pluginModule.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.red, self.green, self.blue = (
            self._spool(name) for name in ("Red", "Green", "Blue")
        )
        self.plugin = self.pluginClass([self.red, self.green, self.blue])
        self.plugin._databaseManager = self.databaseManager

    def _fire(self, event, minutesLater=0.0):
        self.now += minutesLater * MINUTE
        self.plugin.on_event(event, {"path": self.plugin._printer.path})

    def _note(self, *stateIds):
        for stateId in stateIds:
            self.plugin.on_event(Events.PRINTER_STATE_CHANGED, {"state_id": stateId})

    def _start(self):
        self._note("OPERATIONAL")
        self._restart()

    def _restart(self):
        self._note("STARTING")
        self._fire(Events.PRINT_STARTED)
        self._note("PRINTING")

    def _pause(self, minutesLater):
        self._fire(Events.PRINT_PAUSED, minutesLater)
        self._note("PAUSED")

    def _resume(self, minutesLater):
        self._fire(Events.PRINT_RESUMED, minutesLater)
        self._note("PRINTING")

    def _end(self, event, minutesLater):
        self._fire(event, minutesLater)
        self._note("OPERATIONAL")

    def _load(self, spool, toolIndex=0):
        self.plugin._selectedSpools[toolIndex] = spool

    @staticmethod
    def _dates(spool):
        stored = SpoolModel.get_by_id(spool.databaseId)
        return stored.firstUse, stored.lastUse

    def _assertUsedSince(self, spool, timestamp):
        firstUse, lastUse = self._dates(spool)
        self.assertEqual(firstUse, datetime.fromtimestamp(timestamp))
        self.assertGreaterEqual(lastUse, self.testStartedAt)

    def _assertDatedByTheBooking(self, spool):
        firstUse, lastUse = self._dates(spool)
        self.assertGreaterEqual(firstUse, self.testStartedAt)
        self.assertEqual(firstUse, lastUse)

    def _assertUnused(self, *spools):
        for spool in spools:
            with self.subTest(spool=spool.displayName):
                self.assertEqual(self._dates(spool), (None, None))


class TestStreamedPrint(_UseDatesTestCase):
    pluginClass = SerialPlugin

    def _send(self, *lines):
        for line in lines:
            self.plugin.on_sentGCodeHook(None, "sent", line, None, None, tags=FILE_TAGS)

    def test_the_first_use_is_the_start_of_the_print(self):
        # OctoPrint has not analyzed the file yet, and the slicer left no figures in it
        self.plugin.slicedFilament = None
        self._start()
        self._send("M83", "G1 X10 E10")
        self._end(Events.PRINT_DONE, minutesLater=10)
        self._assertUsedSince(self.red, START)

    def test_only_the_spool_of_the_used_tool_is_dated(self):
        self.plugin.slicedFilament = {"tool2": {"length": 10.0}}
        self._start()
        self._send("M83", "T2", "G1 X10 E10")
        self._end(Events.PRINT_DONE, minutesLater=10)
        self._assertUnused(self.red, self.green)
        self._assertUsedSince(self.blue, START)

    def test_a_print_canceled_before_it_extrudes_dates_no_spool(self):
        self._start()
        self._send("G28", "M109 S200")
        self._end(Events.PRINT_CANCELLED, minutesLater=10)
        self._assertUnused(self.red, self.green, self.blue)

    def test_a_pause_before_the_first_extrusion_dates_no_spool(self):
        self._start()
        self._pause(minutesLater=1)
        self._assertUnused(self.red, self.green, self.blue)

    def test_a_first_use_on_record_stays_and_the_last_one_moves_on(self):
        firstUse = datetime(2020, 3, 2, 10, 33)
        self.red.firstUse = firstUse
        self.red.lastUse = datetime(2020, 3, 9, 12, 0)
        self._start()
        self._send("M83", "G1 X10 E10")
        self._end(Events.PRINT_DONE, minutesLater=10)
        self._assertUsedSince(self.red, firstUse.timestamp())

    def test_a_spool_loaded_in_a_pause_was_not_used_before(self):
        # empty in the evening, a new one in the morning
        self._start()
        self._send("M83", "G1 X10 E10")
        self._pause(minutesLater=300)
        self._load(self.green)
        self._send("G1 E50")
        self._resume(minutesLater=480)
        resumedAt = self.now
        self._send("G1 X20 E10")
        self._end(Events.PRINT_DONE, minutesLater=10)
        self._assertUsedSince(self.red, START)
        self._assertUsedSince(self.green, resumedAt)

    def test_a_spool_loaded_in_a_pause_and_then_the_print_restarted(self):
        self._start()
        self._send("M83", "G1 X10 E10")
        self._pause(minutesLater=300)
        self._load(self.green)
        self.now += 480 * MINUTE
        restartedAt = self.now
        self._restart()
        self._send("G1 X10 E10")
        self._end(Events.PRINT_DONE, minutesLater=10)
        self._assertUsedSince(self.red, START)
        self._assertUsedSince(self.green, restartedAt)

    def test_a_spool_loaded_in_a_pause_that_ends_the_print(self):
        self._start()
        self._send("M83", "G1 X10 E10")
        self._pause(minutesLater=300)
        self._load(self.green)
        self._send("G1 E50")
        self._end(Events.PRINT_CANCELLED, minutesLater=480)
        self._assertUsedSince(self.red, START)
        self._assertDatedByTheBooking(self.green)

    def test_a_spool_loaded_without_a_pause_was_not_used_before(self):
        self.plugin.slicedFilament = {"tool1": {"length": 20.0}}
        self._start()
        self._send("M83", "T1", "G1 X10 E10")
        self.now += 300 * MINUTE
        changedAt = self.now
        # as select_spool() does it if the user wants the filament so far on the old one
        self.plugin.commitOdometerData()
        self._load(self.blue, toolIndex=1)
        self._send("G1 X20 E10")
        self._end(Events.PRINT_DONE, minutesLater=10)
        self._assertUnused(self.red)
        self._assertUsedSince(self.green, START)
        self._assertUsedSince(self.blue, changedAt)

    def test_a_spool_that_gets_the_filament_so_far_was_used_from_the_start(self):
        # the user had forgotten to select it
        self._start()
        self._send("M83", "G1 X10 E10")
        self.now += 300 * MINUTE
        self._load(self.green)
        self._send("G1 X20 E10")
        self._end(Events.PRINT_DONE, minutesLater=10)
        self._assertUnused(self.red)
        self._assertUsedSince(self.green, START)


class TestPrintThatThePrinterRuns(_UseDatesTestCase):
    # nothing is streamed, so the odometer counts nothing and the end books it all
    pluginClass = EventPlugin

    def test_the_first_use_is_the_start_of_the_print_despite_a_pause(self):
        self._start()
        self._pause(minutesLater=30)
        self._resume(minutesLater=30)
        self._end(Events.PRINT_DONE, minutesLater=30)
        self._assertUsedSince(self.red, START)
        self._assertUnused(self.green, self.blue)

    def test_an_end_reported_too_early_does_not_hide_the_start(self):
        self._start()
        self._fire(Events.PRINT_DONE, minutesLater=0.1)
        self._assertUnused(self.red)
        self._end(Events.PRINT_DONE, minutesLater=30)
        self._assertUsedSince(self.red, START)

    def test_a_print_that_goes_on_after_a_lost_connection_has_not_begun_again(self):
        # The Bambu connector reports a resumed print as started again.
        self._start()
        self.now += 180 * MINUTE
        self._note("PAUSED", "CLOSED", "CONNECTING", "PAUSED")
        self._fire(Events.PRINT_STARTED, minutesLater=60)
        self._note("PRINTING")
        self._end(Events.PRINT_DONE, minutesLater=60)
        self._assertUsedSince(self.red, START)

    def test_a_print_that_is_paused_when_octoprint_connects_has_its_own_start(self):
        self._start()
        self._end(Events.PRINT_DONE, minutesLater=30)
        self._note("CLOSED")
        self._load(self.green)
        self.now += 600 * MINUTE
        connectedAt = self.now
        self._note("CONNECTING", "PAUSED")
        self._fire(Events.PRINT_STARTED, minutesLater=30)
        self._note("PRINTING")
        self._end(Events.PRINT_DONE, minutesLater=30)
        self._assertUsedSince(self.green, connectedAt)

    def test_a_pause_is_no_start_of_a_print_whose_end_was_reported_too_early(self):
        self._start()
        self._fire(Events.PRINT_DONE)
        self.now += 10 * MINUTE
        self._note("PAUSED")
        self.now += 10 * MINUTE
        self._note("PRINTING")
        self._end(Events.PRINT_DONE, minutesLater=60)
        self._assertUsedSince(self.red, START)

    def test_the_next_print_has_its_own_start(self):
        # A printer on Moonraker does not report the start of a print that was started at
        # its screen.
        self.plugin._printer.path = JOB_PATH
        ends = (Events.PRINT_DONE, Events.PRINT_CANCELLED, Events.PRINT_FAILED)
        for end, minutes, isReported in itertools.product(ends, (0.5, 30), (True, False)):
            with self.subTest(end=end, minutes=minutes, isReported=isReported):
                self.green = self._spool("Green")
                self._load(self.red)
                self.plugin._u1RfidManager = OnMoonraker(0.0)
                self._start()
                self._end(end, minutes)

                self._load(self.green)
                self.now += 600 * MINUTE
                startedAt = self.now
                if isReported:
                    self._start()
                else:
                    self._note("PRINTING")
                self._pause(minutesLater=30)
                self._resume(minutesLater=30)
                self.plugin._u1RfidManager = OnMoonraker(3000.0)
                self._end(Events.PRINT_DONE, minutesLater=30)
                self._assertUsedSince(self.green, startedAt)
