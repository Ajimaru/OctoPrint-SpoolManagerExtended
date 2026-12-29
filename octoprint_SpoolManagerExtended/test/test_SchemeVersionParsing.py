# Tests for how the start reads the stored scheme version.
#
# It used to parse the value with int(result[0]) - the FIRST CHARACTER only - so every
# two-digit version came out as 1: a database at 13 reported "Current databasescheme: 1".
# The auto-upgrade path then compared 1 against the current version and would have
# replayed every migration from the start, which is why that path has been effectively
# unusable since version 10 and why local databases appeared to be "stuck on scheme 1" in
# the logs.
#
# What happens without a readable version is covered by test_DatabaseStart.py.
#
# Uses a real in-memory SQLite database via peewee, like the other DB tests here.
#
# Run with:  python3 octoprint_SpoolManagerExtended/test/test_SchemeVersionParsing.py
# (needs peewee - not available in a bare system python)

import logging
import unittest

import peewee

from octoprint_SpoolManagerExtended.DatabaseManager import MODELS, DatabaseManager
from octoprint_SpoolManagerExtended.models.PluginMetaDataModel import (
    PluginMetaDataModel,
)


class TestSchemeVersionParsing(unittest.TestCase):
    def setUp(self):
        self.database = peewee.SqliteDatabase(":memory:")
        self.database.bind(MODELS)
        self.database.create_tables(MODELS)

        self.databaseManager = DatabaseManager(logging.getLogger("test.dbmanager"), False)
        self.databaseManager._database = self.database
        self.databaseManager._isConnected = True

    def tearDown(self):
        if not self.database.is_closed():
            self.database.close()

    def test_the_whole_value_is_read(self):
        # Single digits worked before the fix too, which is why the bug stayed hidden. Two
        # two-digit versions, so the test does not pass by matching one specific value.
        for value, version in (("9", 9), ("13", 13), ("14", 14), (" 13 ", 13)):
            with self.subTest(value):
                PluginMetaDataModel.delete().execute()
                PluginMetaDataModel.create(
                    key=PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION, value=value
                )

                self.assertEqual(
                    version, self.databaseManager._readOrRestoreSchemeVersion()
                )
                self.assertEqual(value, PluginMetaDataModel.get().value)


if __name__ == "__main__":
    unittest.main()
