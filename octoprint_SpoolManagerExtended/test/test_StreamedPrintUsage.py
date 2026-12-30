"""Tests for a print whose file OctoPrint sends to the printer line by line.

The odometer counts such a print, so what it did not count was not extruded. The plugin
booked an estimate all the same, as for a print the printer runs by itself: a share of the
sliced length for a print canceled while it was still heating, and the whole length once
more for a tool that was booked at a pause and not used again after it.
"""

from octoprint.events import Events

from octoprint_SpoolManagerExtended.test.test_CountFromFirstLine import (
    FILE_TAGS,
    START_TAGS,
    SerialPlugin,
)
from octoprint_SpoolManagerExtended.test.test_PauseByPrinterState import SLICED_LENGTH
from octoprint_SpoolManagerExtended.test.test_PrintStartedAtPrinter import (
    MINUTE,
    _PrinterTestCase,
)


class _SerialTestCase(_PrinterTestCase):
    pluginClass = SerialPlugin

    def _connect(self):
        super()._connect()
        self.secondSpool = self._spool()
        self.plugin._selectedSpools = [self.spool, self.secondSpool]

    def _send(self, *lines, tags=FILE_TAGS):
        for line in lines:
            self.plugin.on_sentGCodeHook(None, "sent", line, None, None, tags=tags)

    def _begin(self, *lines):
        self._send("M110 N0", tags=START_TAGS)
        self._note("STARTING")
        self._fire(Events.PRINT_STARTED)
        self._note("PRINTING")
        self._send(*lines)
        self.now += 10 * MINUTE

    def _pause(self):
        self._note("PAUSING", "PAUSED")
        self._fire(Events.PRINT_PAUSED)
        self.now += MINUTE
        self._fire(Events.PRINT_RESUMED)
        self._note("RESUMING", "PRINTING")

    def _end(self, event=Events.PRINT_DONE, **payload):
        self._fire(event, **payload)
        self._note("OPERATIONAL")
        self.now += MINUTE

    def _used(self):
        return [self.spool.usedLength, self.secondSpool.usedLength]


class TestStreamedPrint(_SerialTestCase):
    def test_one_that_ends_before_it_extrudes_books_nothing(self):
        for event, payload in (
            (Events.PRINT_CANCELLED, {"progress": 2}),
            (Events.PRINT_FAILED, {"progress": 0.02, "reason": "error"}),
            (Events.PRINT_DONE, {}),
        ):
            with self.subTest(event=event):
                self._connect()
                self._begin("G28", "M109 S215")
                self._end(event, **payload)
                self.assertEqual(self._used(), [0.0, 0.0])

    def test_a_tool_not_used_again_after_a_pause_is_booked_once(self):
        self.plugin.slicedFilament = {"tool0": {"length": 10.0}, "tool1": {"length": 5.0}}
        self._begin("M83", "G1 X10 E10")
        self._pause()
        self._send("T1", "G1 X20 E5")
        self._end()
        self.assertEqual(self._used(), [10.0, 5.0])

    def test_a_pause_after_the_last_extrusion_books_nothing_more(self):
        self._begin("M83", "G1 X10 E10")
        self._pause()
        self._send("G28 X", "M84")
        self._end()
        self.assertEqual(self._used(), [10.0, 0.0])

    def test_a_spool_loaded_after_the_last_extrusion_gets_nothing(self):
        self._begin("M83", "G1 X10 E10")
        # what a change of the spool during a print does
        self.plugin.commitOdometerData()
        newSpool = self._spool()
        self.plugin._selectedSpools = [newSpool, self.secondSpool]
        self._send("M84")
        self._end()
        self.assertEqual(self.spool.usedLength, 10.0)
        self.assertEqual(newSpool.usedLength, 0.0)

    def test_the_whole_file_may_be_sent_before_its_start_is_handled(self):
        self._send("M110 N0", tags=START_TAGS)
        self._send("G28", "M84")
        self._note("STARTING")
        self._fire(Events.PRINT_STARTED)
        self._note("PRINTING")
        self.now += 10 * MINUTE
        self._end()
        self.assertEqual(self._used(), [0.0, 0.0])


class TestPrintOfThePrinterAfterAStreamedOne(_SerialTestCase):
    # the odometer does not count these, so they are booked by the sliced length
    def _beginFromSdCard(self):
        # only the commands that start it are sent
        self._send("M23 stand.gco", "M26 S0", "M24", tags=START_TAGS)
        self._beginAtThePrinter()

    def _beginAtThePrinter(self):
        self._note("STARTING")
        self._fire(Events.PRINT_STARTED)
        self._note("PRINTING")
        self.now += 10 * MINUTE

    def _bookedAfterAStreamedPrint(self, begin, *end, **payload):
        self._connect()
        self._begin("M83", "G1 X10 E10")
        self._end()
        self.assertEqual(self.spool.usedLength, 10.0)
        begin()
        self._end(*end, **payload)
        return self.spool.usedLength - 10.0

    def test_a_finished_one_is_booked_by_its_sliced_length(self):
        for begin in (self._beginFromSdCard, self._beginAtThePrinter):
            with self.subTest(begin=begin.__name__):
                booked = self._bookedAfterAStreamedPrint(begin)
                self.assertEqual(booked, SLICED_LENGTH)

    def test_a_canceled_one_is_booked_by_its_progress(self):
        for begin in (self._beginFromSdCard, self._beginAtThePrinter):
            with self.subTest(begin=begin.__name__):
                booked = self._bookedAfterAStreamedPrint(
                    begin, Events.PRINT_CANCELLED, progress=25
                )
                self.assertEqual(booked, SLICED_LENGTH * 0.25)
