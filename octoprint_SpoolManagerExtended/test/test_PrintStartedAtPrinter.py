"""Tests for a print that was started at the screen of a printer on Moonraker.

The connector reports the end of such a print, but not its start: it selects the file, and
the printer's state goes from OPERATIONAL to PRINTING. The plugin took the print for a
part of the one before, so it booked no more than what Klipper counted beyond that one.
"""

from datetime import datetime
from unittest import mock

from octoprint.events import Events

import octoprint_SpoolManagerExtended as pluginModule
from octoprint_SpoolManagerExtended.test.test_CountFromFirstLine import (
    FILE_TAGS,
    START_TAGS,
    SerialPlugin,
)
from octoprint_SpoolManagerExtended.test.test_PauseByPrinterState import (
    SLICED_LENGTH,
    EventPlugin,
)
from octoprint_SpoolManagerExtended.test.test_ProgressPrintUsage import (
    JOB_EVENT,
    JOB_PATH,
    OnMoonraker,
    _ProgressBookingTestCase,
)

MINUTE = 60.0


class SilentMoonraker(OnMoonraker):
    # the connector has its connection, but Klipper cannot be asked for its count
    def __init__(self):
        super().__init__(None)

    def _httpGet(self, *arguments, **keywords):
        return None


class _PrinterTestCase(_ProgressBookingTestCase):
    pluginClass = EventPlugin

    def setUp(self):
        super().setUp()
        self.now = 1_700_000_000.0
        clock = mock.patch.object(pluginModule.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self._connect()

    def _connect(self):
        self.spool = self._spool()
        self.plugin = self.pluginClass([self.spool])
        self.plugin._databaseManager = self.databaseManager
        self.plugin._printer.path = JOB_PATH
        self._note("CONNECTING", "OPERATIONAL")

    def _note(self, *stateIds):
        for stateId in stateIds:
            self.plugin.on_event(Events.PRINTER_STATE_CHANGED, {"state_id": stateId})

    def _fire(self, event, **payload):
        self.plugin.on_event(event, dict(payload, path=self.plugin._printer.path))


class TestPrintStartedAtThePrinter(_PrinterTestCase):
    def _connect(self):
        super()._connect()
        self.plugin._u1RfidManager = SilentMoonraker()

    def _begin(self, isReported=False):
        if isReported:
            self._note("STARTING")
            self._fire(Events.PRINT_STARTED)
        self._note("PRINTING")
        return self.now

    def _end(self, event=Events.PRINT_DONE, **payload):
        self.now += 10 * MINUTE
        self._note("FINISHING" if event == Events.PRINT_DONE else "CANCELLING")
        self._fire(event, **payload)
        self._note("OPERATIONAL")
        self.now += MINUTE

    def _print(self, counted, isReported=False):
        self.plugin._u1RfidManager = OnMoonraker(counted)
        startedAt = self._begin(isReported)
        self._end()
        return startedAt

    def _assertStartedAt(self, startedAt):
        self.assertEqual(
            self.plugin.events(JOB_EVENT)[-1]["job"]["printStartDateTime"],
            datetime.fromtimestamp(startedAt).isoformat(),
        )

    def test_it_is_booked_in_full_whatever_was_printed_before(self):
        for isReported in (True, False):
            for counted in (800.0, 1000.0, 1500.0):
                with self.subTest(isReported=isReported, counted=counted):
                    self._connect()
                    self._print(1000.0, isReported)
                    self._print(counted)
                    self.assertEqual(self.spool.usedLength, 1000.0 + counted)

    def test_it_is_booked_by_the_sliced_plan_if_klipper_does_not_answer(self):
        for _ in range(2):
            self._begin()
            self._end()
        self.assertEqual(self.spool.usedLength, 2 * SLICED_LENGTH)

    def test_a_canceled_one_is_booked_by_its_progress_if_klipper_does_not_answer(self):
        for _ in range(2):
            self._begin()
            self.plugin.on_print_progress("printer", JOB_PATH, 25)
            self._end(Events.PRINT_CANCELLED, progress=25)
        self.assertEqual(self.spool.usedLength, 2 * SLICED_LENGTH * 0.25)

    def test_its_report_tells_its_own_start_and_usage(self):
        self._print(1000.0, isReported=True)
        startedAt = self._print(800.0)
        self._assertStartedAt(startedAt)
        [tool] = self.plugin.events(JOB_EVENT)[-1]["tools"]
        self.assertEqual(tool["usedLength"], 800.0)

    def test_a_reported_start_counts_whether_before_or_after_the_state(self):
        # the Bambu connector reports it first
        startedAt = self.now
        self._fire(Events.PRINT_STARTED)
        self.now += MINUTE
        self._note("PRINTING")
        self._end()
        self._assertStartedAt(startedAt)

        startedAt = self._begin()
        self.now += MINUTE
        self._fire(Events.PRINT_STARTED)
        self._end()
        self._assertStartedAt(startedAt)

    def test_it_goes_on_after_a_pause(self):
        startedAt = self._begin()
        self.now += MINUTE
        self._note("PAUSING", "PAUSED")
        self._fire(Events.PRINT_PAUSED)
        self.now += MINUTE
        self._fire(Events.PRINT_RESUMED)
        self._note("RESUMING", "PRINTING")
        self.plugin._u1RfidManager = OnMoonraker(800.0)
        self._end()
        self._assertStartedAt(startedAt)
        self.assertEqual(self.spool.usedLength, 800.0)

    def test_a_print_started_in_octoprint_begins_when_its_file_has_arrived(self):
        # the printer is STARTING while the connector sends it the file
        self._note("STARTING")
        self.now += 3 * MINUTE
        self._fire(Events.PRINT_STARTED)
        startedAt = self.now
        self._note("PRINTING")
        self._end()
        self._assertStartedAt(startedAt)


class TestUploadToTheSdCard(_PrinterTestCase):
    # OctoPrint says of a serial printer that it is PRINTING while it sends a file to the
    # printer's SD card, and that comes right after OPERATIONAL as well.
    pluginClass = SerialPlugin

    def test_it_is_no_print(self):
        self._note("PRINTING", "OPERATIONAL")
        # the first lines of a print are sent before its start is handled
        self.plugin.on_sentGCodeHook(None, "sent", "M110 N0", None, None, tags=START_TAGS)
        for line in ("M83", "G1 X10 E10"):
            self.plugin.on_sentGCodeHook(None, "sent", line, None, None, tags=FILE_TAGS)
        self._note("STARTING")
        self._fire(Events.PRINT_STARTED)
        self._note("PRINTING")
        self.plugin.on_sentGCodeHook(
            None, "sent", "G1 X20 E10", None, None, tags=FILE_TAGS
        )
        self.now += 10 * MINUTE
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self.spool.usedLength, 20.0)
