"""Tests for starts on a database that is not as expected.

The start used to take a missing scheme version for a new database: peewee says "... does
not exist" about the missing row, and that was the text of PostgreSQL about a missing
table. The tables were dropped and created anew, with every spool in them.
"""

import logging
import shutil
import sqlite3
import tempfile
import unittest

from octoprint_SpoolManagerExtended.DatabaseManager import (
    CURRENT_DATABASE_SCHEME_VERSION,
    DatabaseManager,
)
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel

LOGGER_NAME = "test.databaseStart"


class _StartTestCase(unittest.TestCase):
    def setUp(self):
        self.baseFolder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.baseFolder, True)

    def _start(self):
        # what the plugin does when OctoPrint starts, in a new process each time
        settings = DatabaseManager.DatabaseSettings()
        settings.useExternal = False
        settings.baseFolder = self.baseFolder
        manager = DatabaseManager(logging.getLogger(LOGGER_NAME), False)
        self.addCleanup(manager.closeDatabase)
        manager.initDatabase(settings, lambda *args: None)
        return manager

    def _query(self, sql):
        # straight through sqlite3, independent of any model binding
        path = DatabaseManager.buildDefaultDatabaseFileLocation(self.baseFolder)
        connection = sqlite3.connect(path)
        try:
            rows = connection.execute(sql).fetchall()
            connection.commit()
            return rows
        finally:
            connection.close()

    def _spools(self):
        return [row[0] for row in self._query("SELECT displayName FROM spo_spoolmodel")]

    def _metaData(self):
        return self._query("SELECT key, value FROM spo_pluginmetadatamodel")


class TestUnreadableSchemeVersion(_StartTestCase):
    CURRENT = [("databaseSchemeVersion", str(CURRENT_DATABASE_SCHEME_VERSION))]

    def setUp(self):
        super().setUp()
        self._start().saveSpool(SpoolModel(displayName="Kept", material="PLA"))
        self.assertEqual(self._metaData(), self.CURRENT)

    def test_theSpoolsStayAndTheVersionIsStoredAgain(self):
        damages = {
            "no version": "DELETE FROM spo_pluginmetadatamodel",
            "no number": "UPDATE spo_pluginmetadatamodel SET value = 'unknown'",
            "no table": "DROP TABLE spo_pluginmetadatamodel",
        }
        for name, sql in damages.items():
            with self.subTest(name):
                self._query(sql)

                manager = self._start()

                self.assertEqual(self._spools(), ["Kept"])
                self.assertEqual(self._metaData(), self.CURRENT)
                self.assertFalse(manager.isSchemeUpgradeNeeded())
                self.assertEqual(manager.loadSpool(1).displayName, "Kept")

    def test_aTableOfAnUnknownVersionIsNotTouched(self):
        # It lacks a column, so it is not of the current version - and which upgrades it
        # needs, nobody knows.
        self._query("ALTER TABLE spo_spoolmodel DROP COLUMN dryingTemperature")
        self._query("DELETE FROM spo_pluginmetadatamodel")

        with self.assertLogs(LOGGER_NAME, "ERROR") as logged:
            self._start()

        self.assertEqual(self._spools(), ["Kept"])
        self.assertEqual(self._metaData(), [])
        self.assertIn("lacks the columns dryingTemperature", logged.output[0])


if __name__ == "__main__":
    unittest.main()
