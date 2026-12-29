"""Tests for what PostgreSQL needs done differently, without a server.

Checked are the statements that would be sent, and work on another database while
PostgreSQL is in use. The models are bound to the database in use, and peewee builds some
statements the way of that one, whichever database they are then sent to.
"""

import logging
import unittest
from unittest import mock

import peewee

from octoprint_SpoolManagerExtended.common import ErrorMessages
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
        self.manager = DatabaseManager(logging.getLogger("test.postgres"), False)
        self.manager._database = self.postgres

    def _answering(self, row, columns=("answer",)):
        # stands in for the server: every statement gets this row
        cursor = mock.Mock()
        cursor.description = [(column,) for column in columns]
        cursor.fetchone.return_value = row
        return mock.patch.object(self.postgres, "execute_sql", return_value=cursor)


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


class TestTables(_PostgresInUseTestCase):
    def test_aTableIsLookedForInEverySchemaOfTheSearchPath(self):
        for answer, exists in ((16400, True), (None, False)):
            with self.subTest(answer), self._answering((answer,)) as execute:
                self.assertIs(
                    DatabaseManager._tableExists(self.postgres, SpoolModel), exists
                )
                sql, parameters = execute.call_args.args
                self.assertIn("to_regclass(", sql)
                self.assertEqual(parameters, ('"spo_spoolmodel"',))

    def test_aUserWithoutTheRightToCreateTablesIsTold(self):
        for answer in (False, None):
            with self.subTest(answer), self._answering((answer,)):
                with self.assertRaises(PermissionError) as raised:
                    DatabaseManager._requireRightToCreateTables(self.postgres)
                self.assertEqual(
                    ErrorMessages.classifyConnectionError(raised.exception),
                    "The user may not create tables in this database. Make the user its "
                    "owner, or grant CREATE on the schema.",
                )

        with self._answering((True,)):
            DatabaseManager._requireRightToCreateTables(self.postgres)


class TestIdSequence(_PostgresInUseTestCase):
    def test_itIsMovedPastTheStoredSpools(self):
        with self._answering((120,)) as execute:
            DatabaseManager._advanceIdSequence(self.postgres)

        sql, parameters = execute.call_args.args
        self.assertIn("setval(", sql)
        self.assertEqual(parameters, ('"spo_spoolmodel"', "databaseId"))

    def test_otherDatabasesHaveNone(self):
        with mock.patch.object(peewee.SqliteDatabase, "execute_sql") as execute:
            DatabaseManager._advanceIdSequence(peewee.SqliteDatabase(":memory:"))

        execute.assert_not_called()


class TestStatements(_PostgresInUseTestCase):
    def _orderOf(self, query):
        return query.sql()[0].partition(" ORDER BY ")[2]

    def test_theOrderOfTheTableIsUnambiguous(self):
        # Without the number at the end, equal spools were on two pages or on none.
        # Without the place of the NULLs, those never used were the last used ones.
        orders = {
            ("lastUse", "desc"): '"t1"."lastUse" DESC NULLS LAST, ',
            ("lastUse", "asc"): '"t1"."lastUse" ASC NULLS FIRST, ',
            ("remaining", "desc"): '"t1"."remainingWeight" DESC NULLS LAST, ',
            ("material", "asc"): '"t1"."material" ASC NULLS FIRST, ',
            ("displayName", "asc"): 'Lower("t1"."displayName") ASC NULLS FIRST, ',
            ("unknown", "asc"): "",
        }
        for (sortColumn, sortOrder), expected in orders.items():
            with self.subTest(sortColumn, sortOrder=sortOrder):
                query = SpoolModel.select().order_by(
                    *DatabaseManager._tableOrder(sortColumn, sortOrder)
                )
                self.assertEqual(self._orderOf(query), expected + '"t1"."databaseId" ASC')

    def test_theTemplatesKeepTheirOrder(self):
        self.manager._isConnected = True

        query = self.manager.loadSpoolTemplates(withReusedConnection=True)

        self.assertEqual(self._orderOf(query), '"t1"."databaseId"')

    def test_aSpoolIsLockedWhileItIsSaved(self):
        # Otherwise a change another OctoPrint stores at the same moment is lost.
        with self._answering(None) as execute:
            self.assertIsNone(self.manager._loadSpoolForUpdate(5))

        self.assertTrue(execute.call_args.args[0].endswith(" FOR UPDATE"))


if __name__ == "__main__":
    unittest.main()
