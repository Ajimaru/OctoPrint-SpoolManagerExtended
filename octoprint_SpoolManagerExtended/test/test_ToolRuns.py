# Tests for reading from a G-code file which tool extrudes when, and for splitting
# Klipper's filament count by it.
#
# Run with:  python -m pytest --import-mode=importlib \
#                octoprint_SpoolManagerExtended/test/test_ToolRuns.py

import unittest

from octoprint_SpoolManagerExtended.ToolRuns import ToolRuns


def _runs(*lines):
    return ToolRuns.read((line + "\n").encode() for line in lines)


class TestToolRuns(unittest.TestCase):
    def setUp(self):
        # tool 1 prints 100 mm, tool 0 prints 20 mm, tool 1 prints 300 mm
        self.runs = _runs(
            "M83",
            "T1",
            "G1 X10 E100 ; a comment with E5",
            "T0",
            "G1 X10 E20",
            "T1",
            "G1 X10 E300",
        )

    def assertLengths(self, expected, actual):
        self.assertEqual(sorted(expected), sorted(actual))
        for tool, length in expected.items():
            self.assertAlmostEqual(length, actual[tool], places=6)

    def test_countUpToAPointInTheFileGoesToTheToolsBeforeIt(self):
        self.assertLengths({1: 60.0}, self.runs.lengthsUpTo(60.0))
        self.assertLengths({1: 100.0, 0: 5.0}, self.runs.lengthsUpTo(105.0))
        self.assertLengths({1: 130.0, 0: 20.0}, self.runs.lengthsUpTo(150.0))

    def test_wholeFile(self):
        self.assertAlmostEqual(420.0, self.runs.total)
        self.assertLengths({1: 400.0, 0: 20.0}, self.runs.lengthsUpTo(420.0))

    def test_moreThanTheFileHoldsIsSpreadByTheSharesOfTheFile(self):
        # a macro of the printer may extrude as well
        self.assertLengths({1: 800.0, 0: 40.0}, self.runs.lengthsUpTo(840.0))

    def test_nothingCounted(self):
        self.assertEqual({}, self.runs.lengthsUpTo(0.0))

    def test_retractionsAreTakenOff(self):
        # as Klipper does; the other tool primes what the first one retracted
        runs = _runs("M83", "T0", "G1 E10", "G1 E-2", "T1", "G1 E2", "G1 E10")

        self.assertLengths({0: 8.0, 1: 12.0}, runs.lengthsUpTo(20.0))
        self.assertLengths({0: 8.0, 1: 3.0}, runs.lengthsUpTo(11.0))

    def test_aToolThatOnlyRetractedIsLeftOut(self):
        runs = _runs("M83", "T0", "G1 E-2", "T1", "G1 E10")

        self.assertLengths({1: 5.0}, runs.lengthsUpTo(5.0))

    def test_absoluteExtrusion(self):
        # Klipper starts a tool at zero
        runs = _runs("M82", "T0", "G1 E10", "G92 E0", "G1 E5", "T1", "G1 X1 E7", "G1 E9")

        self.assertLengths({0: 15.0, 1: 9.0}, runs.lengthsUpTo(24.0))

    def test_relativePositionsMakeTheExtruderRelativeToo(self):
        runs = _runs("G91", "G1 E5", "G1 E5", "G90", "G92 E0", "G1 E5", "T1", "G1 E1")

        self.assertLengths({0: 15.0, 1: 1.0}, runs.lengthsUpTo(16.0))

    def test_otherLinesAreNoToolAndNoExtrusion(self):
        runs = _runs(
            "M83",
            "T2 A0",
            "TIMELAPSE_START",
            "M104 T3 S200",
            "M109 S260 T3",
            "G28 E5",
            "G10 E5",
            "EXCLUDE_OBJECT_START NAME=E5",
            "",
            "G1 X1 Y1",
            "G3 X1 Y1 I0.5 J0.5 E.5",
        )

        self.assertLengths({2: 0.5}, runs.lengthsUpTo(0.5))


if __name__ == "__main__":
    unittest.main()
