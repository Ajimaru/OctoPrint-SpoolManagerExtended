# Tests for the start of the odometer's count. OctoPrint sends a file's first lines while
# PRINT_STARTED still waits for its turn, so the count starts with the tagged command
# ahead of them - and leaves the count of a print alone whose end is not booked yet.
#
# Run with:  .venv/bin/python -m pytest
# octoprint_SpoolManagerExtended/test/test_CountFromFirstLine.py

from octoprint.events import Events

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.newodometer import NewFilamentOdometer
from octoprint_SpoolManagerExtended.test.test_PauseByPrinterState import EventPlugin
from octoprint_SpoolManagerExtended.test.test_ProgressPrintUsage import (
    _ProgressBookingTestCase,
)

FILE_TAGS = {"source:file", "filepos:0"}
START_TAGS = {"trigger:comm.start_print", "trigger:comm.reset_line_numbers"}


class SerialPlugin(EventPlugin):
    PRINT_START_TAG = SpoolmanagerPlugin.PRINT_START_TAG
    FILE_LINE_TAG = SpoolmanagerPlugin.FILE_LINE_TAG
    on_sentGCodeHook = SpoolmanagerPlugin.on_sentGCodeHook
    _countFromFirstLine = SpoolmanagerPlugin._countFromFirstLine

    def __init__(self, spools):
        super().__init__(spools)
        self._printer.path = "part.gcode"
        self.shown = []
        self.myFilamentOdometer = NewFilamentOdometer(
            lambda lengths: self.shown.append(list(lengths))
        )


class TestCountFromFirstLine(_ProgressBookingTestCase):
    def setUp(self):
        super().setUp()
        self._newPlugin()

    def _newPlugin(self):
        self.spools = [self._spool(), self._spool()]
        self.plugin = SerialPlugin(self.spools)
        self.plugin._databaseManager = self.databaseManager

    def _send(self, *lines, tags=FILE_TAGS):
        for line in lines:
            self.plugin.on_sentGCodeHook(
                None, "sent", line, None, None, subcode=None, tags=tags
            )

    def _sendAgain(self, *lines):
        # The printer asked for them again: OctoPrint calls the hook once more, and what
        # tells such a line is that it has no tags, not even an empty set.
        self._send(*lines, tags=None)

    def _sendStart(self):
        self._send("M110 N0", tags=START_TAGS)

    def _fire(self, event):
        self.plugin.on_event(event, {"path": "part.gcode"})

    def _used(self):
        return [spool.usedLength or 0.0 for spool in self.spools]

    def _print(self, *lines):
        self._sendStart()
        self._fire(Events.PRINT_STARTED)
        self._send(*lines)
        self._fire(Events.PRINT_DONE)

    def test_the_modes_of_the_first_lines_are_kept(self):
        self._sendStart()
        self._send("G90", "M83")
        self._fire(Events.PRINT_STARTED)
        self._send("G1 X10 E10", "G1 X20 E10", "G1 X30 E10")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [30.0, 0.0])

    def test_the_tool_of_the_first_lines_is_kept(self):
        self._sendStart()
        self._send("T1", "M83")
        self._fire(Events.PRINT_STARTED)
        self._send("G1 X10 E10", "G1 X20 E10")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [0.0, 20.0])

    def test_the_extrusion_of_the_first_lines_counts(self):
        self._sendStart()
        self._send("M83", "G1 X10 E10")
        self._fire(Events.PRINT_STARTED)
        self._send("G1 X20 E10")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [20.0, 0.0])

    def test_the_same_holds_for_absolute_extrusion(self):
        self._sendStart()
        self._send("M82", "G92 E0", "G1 X10 E10", "G92 E0")
        self._fire(Events.PRINT_STARTED)
        self._send("G1 X20 E10", "G1 X30 E25")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [35.0, 0.0])

    def test_the_event_may_be_faster_than_the_first_line(self):
        self._send("M83", "G1 E50", tags=set())
        self._fire(Events.PRINT_STARTED)
        self._sendStart()
        self._send("M83", "G1 X10 E10", "G1 X20 E10")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [20.0, 0.0])

    def test_extrusion_between_two_prints_does_not_count(self):
        self._print("M83", "G1 X10 E10")
        self._send("M83", "G1 E50", "M82", tags=set())
        self._print("M83", "G1 X10 E10")
        self.assertEqual(self._used(), [20.0, 0.0])

    def test_a_file_starts_absolute_and_on_the_first_tool(self):
        self._print("M83", "T1", "G1 X10 E10")
        self.assertEqual(self._used(), [0.0, 10.0])
        self._print("G92 E0", "G1 X10 E10", "G1 X20 E20")
        self.assertEqual(self._used(), [20.0, 10.0])

    def test_a_print_that_is_not_booked_yet_keeps_its_count(self):
        self._sendStart()
        self._fire(Events.PRINT_STARTED)
        self._send("M83", "T1", "G1 X10 E100")
        # the next print starts before the end of this one is handled
        self._sendStart()
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [0.0, 100.0])
        self._send("M83")
        self._fire(Events.PRINT_STARTED)
        self._send("G1 X10 E10", "G1 X20 E10")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [20.0, 100.0])

    def test_the_first_lines_count_after_a_booked_print_as_well(self):
        self._print("M83", "G1 X10 E10")
        self._sendStart()
        self._send("M83", "G1 X10 E10")
        self._fire(Events.PRINT_STARTED)
        self._send("G1 X20 E10")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [30.0, 0.0])

    def test_no_mode_of_a_print_not_booked_yet_reaches_the_next_file(self):
        for mode in ("G91", "M83", "M605 S2", "T1"):
            with self.subTest(mode=mode):
                self._newPlugin()
                self._sendStart()
                self._fire(Events.PRINT_STARTED)
                self._send("T1", "T0", "G1 X10 E10", mode)
                self._sendStart()
                self._fire(Events.PRINT_DONE)
                self.assertEqual(self._used(), [10.0, 0.0])
                # absolute, and without setting E first
                self._fire(Events.PRINT_STARTED)
                self._send("G1 X10 E10", "G1 X20 E20")
                self._fire(Events.PRINT_DONE)
                self.assertEqual(self._used(), [30.0, 0.0])

    def test_a_print_restarted_out_of_its_pause_starts_with_the_defaults(self):
        self._sendStart()
        self._fire(Events.PRINT_STARTED)
        self._send("M83", "T1", "G1 X10 E10")
        self._fire(Events.PRINT_PAUSED)
        self._sendStart()
        self._fire(Events.PRINT_STARTED)
        self._send("G92 E0", "G1 X10 E10", "G1 X20 E20")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [20.0, 10.0])

    def test_a_canceled_print_does_not_add_to_the_next_one(self):
        self._sendStart()
        self._fire(Events.PRINT_STARTED)
        self._send("M83", "G1 X10 E10")
        self._fire(Events.PRINT_CANCELLED)
        self._fire(Events.PRINT_FAILED)
        self._send("M83", "G1 E50", tags=set())
        self._print("M83", "G1 X10 E10")
        self.assertEqual(self._used(), [20.0, 0.0])

    def test_without_the_tagged_command_the_event_starts_the_count(self):
        self._send("M83", "G1 E50", tags=set())
        self._fire(Events.PRINT_STARTED)
        self._send("G1 X10 E10", "G1 X20 E10")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [20.0, 0.0])

    def test_the_shown_extrusion_starts_at_zero(self):
        self._send("M83", "G1 E50", tags=set())
        self._sendStart()
        self.assertEqual(self.plugin.shown[-1], [0.0])
        self._fire(Events.PRINT_STARTED)
        self._send("M83", "G1 E50", tags=set())
        self._fire(Events.PRINT_DONE)
        self._send("G1 E50", tags=set())
        self._fire(Events.PRINT_STARTED)
        self.assertEqual(self.plugin.shown[-1], [0.0])

    def test_a_line_the_printer_asks_for_again_counts_once(self):
        self._sendStart()
        self._fire(Events.PRINT_STARTED)
        self._send("M83", "G1 X10 E10", "G1 X20 E10")
        self._sendAgain("G1 X20 E10")
        self._send("G1 X30 E10")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [30.0, 0.0])

    def test_lines_asked_for_again_across_a_reset_of_e_count_once(self):
        # absolute extrusion: after the reset, E100 looks like another 100 mm
        self._sendStart()
        self._fire(Events.PRINT_STARTED)
        self._send("M82", "G92 E0", "G1 X10 E100", "G92 E0")
        self._sendAgain("G1 X10 E100", "G92 E0")
        self._send("G1 X20 E20")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [120.0, 0.0])

    def test_the_start_asked_for_again_keeps_the_count(self):
        self._sendStart()
        self._send("M83", "G1 X10 E10")
        self._sendAgain("M110 N0")
        self._fire(Events.PRINT_STARTED)
        self._send("G1 X20 E10")
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [20.0, 0.0])

    def test_a_line_that_is_not_from_the_file_counts_during_a_print(self):
        # typed into the terminal, or sent by a plugin: tags, but none in them
        self._sendStart()
        self._fire(Events.PRINT_STARTED)
        self._send("M83", "G1 X10 E10")
        self._send("G1 E5", tags=set())
        # no word about tags is no line without tags
        self.plugin.on_sentGCodeHook(None, "sent", "G1 E2", None, None)
        self._fire(Events.PRINT_DONE)
        self.assertEqual(self._used(), [17.0, 0.0])
