# Tests for OctoPrint's setting whether G90/G91 switch the extruder as well. It is not one
# of the plugin's own settings, and a change has to count without a restart. The settings
# are OctoPrint's real ones, as a fake would answer for any path.
#
# Run with:  .venv/bin/python -m pytest
# octoprint_SpoolManagerExtended/test/test_G90Setting.py

import logging
import os
import shutil
import tempfile

from octoprint.events import Events
from octoprint.plugin import plugin_settings
from octoprint.settings import Settings

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.PrinterUploadAnalysis import PrinterUploadAnalysis
from octoprint_SpoolManagerExtended.test.test_CountFromFirstLine import SerialPlugin
from octoprint_SpoolManagerExtended.test.test_ProgressPrintUsage import (
    _ProgressBookingTestCase,
)

SETTING = ["feature", "g90InfluencesExtruder"]
# relative until G90, for a firmware that switches the extruder with it
GCODE = ["M83", "G1 E5", "G90", "G92 E0", "G1 X10 E10", "G1 X20 E20", "G1 X30 E30"]
SWITCHED, NOT_SWITCHED = 35.0, 65.0


class G90Plugin(SerialPlugin):
    _applyG90Setting = SpoolmanagerPlugin._applyG90Setting

    def __init__(self, spools, settings, dataFolder):
        super().__init__(spools)
        self._settings = plugin_settings("SpoolManagerExtended", {}, settings=settings)
        self._printerUploadAnalysis = PrinterUploadAnalysis(
            logging.getLogger("test.g90setting"), dataFolder
        )
        self._applyG90Setting()


class TestG90Setting(_ProgressBookingTestCase):
    def setUp(self):
        super().setUp()
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.settings = Settings(basedir=self.folder)

    def _plugin(self):
        plugin = G90Plugin([self._spool()], self.settings, self.folder)
        plugin._databaseManager = self.databaseManager
        return plugin

    def _counted(self, plugin):
        plugin.myFilamentOdometer.reset()
        for line in GCODE:
            plugin.on_sentGCodeHook(None, "sent", line, None, None, tags=set())
        return plugin.myFilamentOdometer.getExtrusionAmount()[0]

    def _analysed(self, plugin):
        path = os.path.join(self.folder, "part.gcode")
        with open(path, "w") as gcodeFile:
            gcodeFile.write("\n".join(GCODE))
        filament, _positions = plugin._printerUploadAnalysis.analyse(path)
        return filament["tool0"]["length"]

    def test_off_by_default(self):
        plugin = self._plugin()
        self.assertEqual(self._counted(plugin), NOT_SWITCHED)
        self.assertEqual(self._analysed(plugin), NOT_SWITCHED)

    def test_octoprints_setting_applies_from_the_start(self):
        self.settings.setBoolean(SETTING, True)
        plugin = self._plugin()
        self.assertEqual(self._counted(plugin), SWITCHED)
        self.assertEqual(self._analysed(plugin), SWITCHED)

    def test_a_change_applies_without_a_restart(self):
        plugin = self._plugin()
        for flag, length in ((True, SWITCHED), (False, NOT_SWITCHED)):
            with self.subTest(flag=flag):
                self.settings.setBoolean(SETTING, flag)
                plugin.on_event(Events.SETTINGS_UPDATED, {})
                self.assertEqual(self._counted(plugin), length)
                self.assertEqual(self._analysed(plugin), length)
