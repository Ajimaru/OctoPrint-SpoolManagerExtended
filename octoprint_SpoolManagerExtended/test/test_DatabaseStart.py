"""Tests for starts on a database that is not as expected.

The start used to take a missing scheme version for a new database: peewee says "... does
not exist" about the missing row, and that was the text of PostgreSQL about a missing
table. The tables were dropped and created anew, with every spool in them.

An error during the start disabled the whole plugin, and with it the settings that could
have named another database.

A new database that could not be reached at the start, or when it was selected, stayed
without tables until the next start.

With an old peewee every table was missing.
"""

import contextlib
import logging
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

import peewee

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
        self.clientMessages = []
        manager.initDatabase(settings, lambda *args: self.clientMessages.append(args))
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


class TestOldPeewee(_StartTestCase):
    def test_theTablesAreFound(self):
        # Before 3.14.10 peewee looks for a table by its name only, and does not find the
        # one of a model.
        def byNameOnly(database, table_name, schema=None):
            return table_name in database.get_tables(schema=schema)

        self._start().saveSpool(SpoolModel(displayName="Kept"))
        # the next start has to notice that this is not the current scheme
        self._query("ALTER TABLE spo_spoolmodel DROP COLUMN rfidTagKeySource")
        self._query("UPDATE spo_pluginmetadatamodel SET value = '13'")

        with mock.patch.object(peewee.Database, "table_exists", byNameOnly):
            manager = self._start()
            self.assertEqual(manager.loadSpool(1).displayName, "Kept")
            metadata = manager.loadDatabaseMetaInformations()

        self.assertEqual(metadata["localSpoolItemCount"], 1)


class TestTablesThatCannotBeCreated(_StartTestCase):
    def test_theStartGoesOn(self):
        # such as a user without the right to do so, the default from PostgreSQL 15 on
        denied = peewee.ProgrammingError("permission denied for schema public")

        with mock.patch.object(DatabaseManager, "_createTables", side_effect=denied):
            with self.assertLogs(LOGGER_NAME, "ERROR"):
                manager = self._start()

        self.assertFalse(manager.isActiveDatabaseReady(manager.getDatabaseSettings()))
        self.assertFalse(manager.isConnected())

    def test_anotherOctoPrintWasFaster(self):
        # Both found an empty database; the server lets only one of them create a table.
        createTables = DatabaseManager._createTables

        def createdByTheOther(database):
            createTables(database)
            raise peewee.IntegrityError("duplicate key value violates pg_type_typname")

        faster = staticmethod(createdByTheOther)
        with mock.patch.object(DatabaseManager, "_createTables", faster):
            with self.assertNoLogs(LOGGER_NAME, "ERROR"):
                manager = self._start()

        self.assertTrue(manager.isActiveDatabaseReady(manager.getDatabaseSettings()))
        self.assertIsNotNone(manager.saveSpool(SpoolModel(displayName="First")))
        self.assertEqual(self.clientMessages, [])


class TestDatabaseReachedLater(_StartTestCase):
    @contextlib.contextmanager
    def _outage(self):
        failure = peewee.OperationalError("unable to open database file")
        with mock.patch.object(peewee.SqliteDatabase, "_connect", side_effect=failure):
            with self.assertLogs(LOGGER_NAME, "ERROR"):
                yield

    def _assertUsable(self, manager):
        with self.assertNoLogs(LOGGER_NAME, "ERROR"):
            self.assertIsNotNone(manager.saveSpool(SpoolModel(displayName="First")))
        self.assertEqual(self._spools(), ["First"])
        self.assertEqual(self.clientMessages, [])
        self.assertTrue(manager.isActiveDatabaseReady(manager.getDatabaseSettings()))

    def test_afterAStartWithoutItTheTablesAreCreated(self):
        with self._outage():
            manager = self._start()

        self._assertUsable(manager)

    def test_soTheyAreIfItWasSelectedMeanwhile(self):
        manager = self._start()
        self.baseFolder = os.path.join(self.baseFolder, "other")
        os.mkdir(self.baseFolder)
        settings = manager.getDatabaseSettings()
        settings.baseFolder = self.baseFolder
        settings.fileLocation = DatabaseManager.buildDefaultDatabaseFileLocation(
            self.baseFolder
        )

        with self._outage():
            manager.createMissingTables(settings)
        manager.assignNewDatabaseSettings(settings)

        self._assertUsable(manager)

    def test_whatFailedWithTheDatabaseIsNotTriedEveryTime(self):
        denied = peewee.ProgrammingError("permission denied for schema public")

        with mock.patch.object(
            DatabaseManager, "_createTables", side_effect=denied
        ) as createTables:
            with self.assertLogs(LOGGER_NAME, "ERROR"):
                manager = self._start()
                for _ in range(3):
                    manager.loadSpool(1)

        createTables.assert_called_once()


if __name__ == "__main__":
    unittest.main()
