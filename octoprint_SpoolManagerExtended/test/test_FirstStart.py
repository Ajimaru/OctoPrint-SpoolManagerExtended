"""
Tests that the first start with a new local database logs no error.

A new SQLite file has no tables yet, so reading the scheme version fails with
"no such table"; that is the expected way to find out the tables must be created and
belongs in an info line, not in an ERROR with a traceback.
"""

import logging
import os
import shutil
import tempfile
import unittest

from octoprint_SpoolManagerExtended import DatabaseManager
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel


class _ErrorRecorder(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self)
        self.records = []

    def emit(self, record):
        if record.levelno >= logging.ERROR:
            self.records.append(record)


class TestFirstStart(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.logger = logging.getLogger("test.firstStart")
        self.recorder = _ErrorRecorder()
        self.logger.addHandler(self.recorder)
        self.databaseManager = DatabaseManager(self.logger, False)

    def tearDown(self):
        self.databaseManager.closeDatabase()
        self.logger.removeHandler(self.recorder)
        shutil.rmtree(self.folder)

    def test_new_database_is_created_without_error(self):
        settings = DatabaseManager.DatabaseSettings()
        settings.useExternal = False
        settings.baseFolder = self.folder
        self.databaseManager.initDatabase(settings, lambda *args: None)
        self.databaseManager.connectoToDatabase()

        self.assertTrue(os.path.exists(settings.fileLocation))
        self.assertEqual(0, SpoolModel.select().count())
        self.assertEqual([], [record.getMessage() for record in self.recorder.records])


if __name__ == "__main__":
    unittest.main()
