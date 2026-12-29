"""Tests for what PostgreSQL needs done differently, without a server.

The models are bound to the database in use, and peewee builds some statements the way of
that one, whichever database they are then sent to.
"""

import unittest

import peewee

from octoprint_SpoolManagerExtended.DatabaseManager import (
    CURRENT_DATABASE_SCHEME_VERSION,
    MODELS,
    DatabaseManager,
)
from octoprint_SpoolManagerExtended.models.PluginMetaDataModel import (
    PluginMetaDataModel,
)
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel


class _PostgresInUseTestCase(unittest.TestCase):
    def setUp(self):
        for model in MODELS:
            self.addCleanup(model.bind, model._meta.database)
        self.postgres = peewee.PostgresqlDatabase("unused")
        self.postgres.bind(MODELS)


class TestOtherDatabaseWhilePostgresIsInUse(_PostgresInUseTestCase):
    def setUp(self):
        super().setUp()
        self.other = peewee.SqliteDatabase(":memory:")
        self.addCleanup(self.other.close)
        DatabaseManager._createTables(self.other)

    def _spools(self):
        query = SpoolModel.select().order_by(SpoolModel.databaseId).bind(self.other)
        return [(spool.databaseId, spool.displayName) for spool in query]

    def test_theTablesGetTheirSchemeVersion(self):
        # its row was missing in MySQL, and the next start deleted all spools
        for recreate in (False, True):
            with self.subTest(recreate=recreate):
                if recreate:
                    DatabaseManager._recreateTables(self.other)

                (row,) = PluginMetaDataModel.select().bind(self.other)
                self.assertEqual(row.value, str(CURRENT_DATABASE_SCHEME_VERSION))

    def test_spoolsCanBeStored(self):
        DatabaseManager._insertSpool(self.other, {"databaseId": 7, "displayName": "a"})
        DatabaseManager._insertSpool(self.other, {"displayName": "b"})

        self.assertEqual(self._spools(), [(7, "a"), (8, "b")])


if __name__ == "__main__":
    unittest.main()
