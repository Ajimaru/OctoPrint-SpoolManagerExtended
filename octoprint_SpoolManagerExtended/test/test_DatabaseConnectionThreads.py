# Tests for DatabaseManager's connection handling across threads.
#
# Observed on a live instance: saving a spool in the edit dialog answered "modified
# elsewhere" (HTTP 409) although nothing had changed. A request running in parallel - the
# dialog's OctoScale NFC poll - opened and closed a connection of its own in the middle of
# the save. "Connected" was a single flag for all threads, and every connect built and
# bound a new database object, so the saving thread was told "Database not connected" and
# saveSpool() returned None, which the API reported as a version conflict.
#
# The other thread is always run to completion with join() between two steps of the test
# thread. That makes the interleaving deterministic: what matters is that another thread's
# complete connect/close lands in the middle of this thread's work, not how a scheduler
# happens to line the two up.
#
# A real SQLite file on purpose: ":memory:" is private to a single connection, and the
# point here is exactly that every thread has a connection of its own.
#
# Run with:  python -m pytest --import-mode=importlib \
#                octoprint_SpoolManagerExtended/test/test_DatabaseConnectionThreads.py

import copy
import datetime
import logging
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock

import flask
import peewee

from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI
from octoprint_SpoolManagerExtended.DatabaseManager import (
    SAVE_OUTCOME_DATABASE_ERROR,
    SAVE_OUTCOME_DELETED,
    SAVE_OUTCOME_SAVED,
    SAVE_OUTCOME_VERSION_CONFLICT,
    DatabaseManager,
)
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel


def _runInOtherThread(function):
    # runs function() in a thread of its own and waits for it; its exception is re-raised
    result = {}

    def target():
        try:
            result["value"] = function()
        except Exception as exception:
            result["error"] = exception

    thread = threading.Thread(target=target)
    thread.start()
    thread.join()
    if "error" in result:
        raise result["error"]
    return result.get("value")


class _DatabaseManagerTestCase(unittest.TestCase):
    def setUp(self):
        self.baseFolder = tempfile.mkdtemp()
        self.databaseSettings = DatabaseManager.DatabaseSettings()
        self.databaseSettings.useExternal = False
        self.databaseSettings.baseFolder = self.baseFolder
        self.clientMessages = []
        self.databaseManager = DatabaseManager(
            logging.getLogger("test.connectionThreads"), False
        )
        self.databaseManager.initDatabase(self.databaseSettings, self._clientMessage)

    def tearDown(self):
        try:
            self.databaseManager.closeDatabase()
        finally:
            shutil.rmtree(self.baseFolder, ignore_errors=True)

    def _clientMessage(self, *args):
        self.clientMessages.append(args)

    def _createSpool(self, displayName="Test spool"):
        spoolModel = SpoolModel()
        spoolModel.displayName = displayName
        spoolModel.material = "PLA"
        databaseId = self.databaseManager.saveSpool(spoolModel)
        self.assertIsNotNone(databaseId)
        return databaseId


class TestConnectionStatePerThread(_DatabaseManagerTestCase):
    def test_otherThreadsCloseDoesNotDisconnectThisThread(self):
        # The observed failure: this thread holds its connection for a save while another
        # thread runs a complete non-reused call - connect, query, close - in between.
        manager = self.databaseManager
        databaseId = self._createSpool()

        manager.connectoToDatabase()
        spoolModel = manager.loadSpool(databaseId, withReusedConnection=True)
        self.assertIsNotNone(spoolModel)

        _runInOtherThread(lambda: manager.loadSpool(databaseId))

        self.assertTrue(manager.isConnected())
        spoolModel.displayName = "Renamed"
        savedDatabaseId = manager.saveSpool(
            spoolModel, withReusedConnection=True, suppressConflictMessage=True
        )
        manager.closeDatabase()

        self.assertEqual(savedDatabaseId, databaseId)
        self.assertEqual(manager.getLastSaveOutcome(), SAVE_OUTCOME_SAVED)
        self.assertEqual(manager.loadSpool(databaseId).displayName, "Renamed")

    def test_otherThreadsCallDoesNotRebindTheModels(self):
        # Rebinding on every connect pointed this thread's queries at an object it had
        # never connected, in the middle of its own work.
        manager = self.databaseManager
        databaseId = self._createSpool()

        manager.connectoToDatabase()
        boundBefore = SpoolModel._meta.database
        _runInOtherThread(lambda: manager.loadSpool(databaseId))

        self.assertIs(SpoolModel._meta.database, boundBefore)
        manager.closeDatabase()

    def test_nestedConnectInTheSameThreadKeepsTheConnection(self):
        manager = self.databaseManager
        manager.connectoToDatabase()
        connection = SpoolModel._meta.database.connection()

        self.assertTrue(manager.connectoToDatabase())
        self.assertIs(SpoolModel._meta.database.connection(), connection)
        manager.closeDatabase()

    def test_leftoverConnectionIsReplacedOnConnect(self):
        # A query after closeDatabase() reopens a connection through peewee's autoconnect,
        # and nobody ever closes that one. The next connect must not hand it out again.
        manager = self.databaseManager
        self._createSpool()
        manager.connectoToDatabase()
        manager.closeDatabase()

        SpoolModel.select().count()
        database = SpoolModel._meta.database
        self.assertFalse(database.is_closed())
        leftover = database.connection()

        manager.connectoToDatabase()
        self.assertIsNot(database.connection(), leftover)
        manager.closeDatabase()
        self.assertTrue(database.is_closed())

    def test_changedSettingsBindANewDatabase(self):
        manager = self.databaseManager
        manager.connectoToDatabase()
        firstDatabase = SpoolModel._meta.database
        manager.closeDatabase()

        otherFolder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, otherFolder, True)
        otherSettings = copy.copy(self.databaseSettings)
        otherSettings.fileLocation = os.path.join(otherFolder, "other.db")
        manager.assignNewDatabaseSettings(otherSettings)

        manager.connectoToDatabase()
        self.assertIsNot(SpoolModel._meta.database, firstDatabase)
        self.assertEqual(SpoolModel._meta.database.database, otherSettings.fileLocation)
        manager.closeDatabase()

    def test_settingsChangedInPlaceAreNoticed(self):
        # some callers switch the database by changing the live settings object's fields
        manager = self.databaseManager
        manager.connectoToDatabase()
        firstDatabase = SpoolModel._meta.database
        manager.closeDatabase()

        otherFolder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, otherFolder, True)
        self.databaseSettings.fileLocation = os.path.join(otherFolder, "other.db")

        manager.connectoToDatabase()
        self.assertIsNot(SpoolModel._meta.database, firstDatabase)
        manager.closeDatabase()


class TestMetaInformations(_DatabaseManagerTestCase):
    def test_metaInformationsLeaveLiveSettingsAndBindingAlone(self):
        # With no argument (the Storage tab) this used to rewrite the live settings to
        # "local sqlite" for the local half and connect through the shared binding, so any
        # request in that window - writes included - went to the local file.
        manager = self.databaseManager
        self._createSpool()
        manager.connectoToDatabase()
        boundBefore = SpoolModel._meta.database
        manager.closeDatabase()

        liveSettings = manager._databaseSettings
        # an external database nobody listens for: the local half still has to be read
        liveSettings.useExternal = True
        liveSettings.type = "mysql"
        liveSettings.host = "127.0.0.1"
        liveSettings.port = 1
        liveSettings.name = "spoolmanager"
        liveSettings.user = "spoolmanager"
        liveSettings.password = ""
        settingsBefore = dict(vars(liveSettings))

        seenSettings = []
        originalConnect = manager.connectoToDatabase

        def recordingConnect(*args, **kwargs):
            seenSettings.append(
                (manager._databaseSettings.useExternal, manager._databaseSettings.type)
            )
            return originalConnect(*args, **kwargs)

        manager.connectoToDatabase = recordingConnect
        result = manager.loadDatabaseMetaInformations()

        self.assertEqual(seenSettings, [])
        self.assertEqual(dict(vars(liveSettings)), settingsBefore)
        self.assertIs(SpoolModel._meta.database, boundBefore)
        self.assertEqual(result["localSpoolItemCount"], 1)
        self.assertEqual(result["externalSpoolItemCount"], "-")
        self.assertFalse(result["success"])
        self.assertNotEqual(result["errorMessage"], "")

    def test_metaInformationsForTheActiveLocalDatabase(self):
        self._createSpool()
        self._createSpool("Second spool")

        result = self.databaseManager.loadDatabaseMetaInformations()

        self.assertTrue(result["success"])
        self.assertEqual(result["localSpoolItemCount"], 2)
        self.assertEqual(
            str(result["localSchemeVersionFromDatabaseModel"]),
            str(result["schemeVersionFromPlugin"]),
        )


class TestUpdatedTimestamp(_DatabaseManagerTestCase):
    # SpoolModel.updated used to keep the creation time forever: it only had a column
    # default and saveSpool() never touched it.
    def _backdate(self, databaseId, when):
        SpoolModel.update(created=when, updated=when).where(
            SpoolModel.databaseId == databaseId
        ).execute()

    def test_saving_a_spool_refreshes_updated(self):
        manager = self.databaseManager
        databaseId = self._createSpool()
        longAgo = datetime.datetime(2020, 1, 1, 12, 0)
        self._backdate(databaseId, longAgo)
        spoolModel = manager.loadSpool(databaseId)
        spoolModel.displayName = "renamed"

        before = datetime.datetime.now().replace(microsecond=0)
        self.assertEqual(manager.saveSpool(spoolModel), databaseId)

        stored = manager.loadSpool(databaseId)
        self.assertGreaterEqual(stored.updated, before)
        # created is the other half of the pair and must stay where it was
        self.assertEqual(longAgo, stored.created)

    def test_a_refused_save_leaves_updated_alone(self):
        manager = self.databaseManager
        databaseId = self._createSpool()
        longAgo = datetime.datetime(2020, 1, 1, 12, 0)
        self._backdate(databaseId, longAgo)
        stale = manager.loadSpool(databaseId)
        fresh = manager.loadSpool(databaseId)
        self.assertEqual(manager.saveSpool(fresh), databaseId)
        updatedByTheFirstSave = manager.loadSpool(databaseId).updated

        stale.displayName = "second"
        self.assertIsNone(manager.saveSpool(stale, suppressConflictMessage=True))

        self.assertEqual(updatedByTheFirstSave, manager.loadSpool(databaseId).updated)


class TestSaveOutcome(_DatabaseManagerTestCase):
    def test_versionConflict(self):
        manager = self.databaseManager
        databaseId = self._createSpool()
        stale = manager.loadSpool(databaseId)
        fresh = manager.loadSpool(databaseId)
        fresh.displayName = "first"
        self.assertEqual(manager.saveSpool(fresh), databaseId)

        stale.displayName = "second"
        self.assertIsNone(manager.saveSpool(stale, suppressConflictMessage=True))
        self.assertEqual(manager.getLastSaveOutcome(), SAVE_OUTCOME_VERSION_CONFLICT)

    def test_deletedSpool(self):
        manager = self.databaseManager
        databaseId = self._createSpool()
        spoolModel = manager.loadSpool(databaseId)
        manager.deleteSpool(databaseId)

        self.assertIsNone(manager.saveSpool(spoolModel, suppressConflictMessage=True))
        self.assertEqual(manager.getLastSaveOutcome(), SAVE_OUTCOME_DELETED)

    def test_noConnectionIsADatabaseError(self):
        manager = self.databaseManager
        databaseId = self._createSpool()
        spoolModel = manager.loadSpool(databaseId)
        manager.closeDatabase()

        self.assertIsNone(manager.saveSpool(spoolModel, withReusedConnection=True))
        self.assertEqual(manager.getLastSaveOutcome(), SAVE_OUTCOME_DATABASE_ERROR)

    def test_failedWriteIsNotReportedAsSaved(self):
        # Used to answer with the spool's id: the caller took a failed write for a stored
        # one and adopted the version bumped for it, so its next save hit a false
        # conflict.
        manager = self.databaseManager
        databaseId = self._createSpool()
        spoolModel = manager.loadSpool(databaseId)
        versionInDatabase = spoolModel.version

        def failingSave(*args, **kwargs):
            raise RuntimeError("simulated write failure")

        spoolModel.save = failingSave

        self.assertIsNone(manager.saveSpool(spoolModel))
        self.assertEqual(manager.getLastSaveOutcome(), SAVE_OUTCOME_DATABASE_ERROR)
        self.assertEqual(manager.loadSpool(databaseId).version, versionInDatabase)

    def test_aFailedCommitIsNotReportedAsSaved(self):
        manager = self.databaseManager
        spoolModel = manager.loadSpool(self._createSpool())
        spoolModel.displayName = "Renamed"
        failure = peewee.OperationalError("disk I/O error")

        with mock.patch.object(SpoolModel._meta.database, "commit", side_effect=failure):
            self.assertIsNone(manager.saveSpool(spoolModel))

        self.assertEqual(manager.getLastSaveOutcome(), SAVE_OUTCOME_DATABASE_ERROR)
        self.assertEqual(len(self.clientMessages), 1, self.clientMessages)
        stored = manager.loadSpool(spoolModel.databaseId)
        self.assertEqual(stored.displayName, "Test spool")

    def test_aConnectionLostAfterTheCommitDoesNotUndoTheSave(self):
        # The save began another transaction after its commit. When that failed, a stored
        # spool was reported as not saved, and the filament of a print booked twice.
        manager = self.databaseManager
        spoolModel = manager.loadSpool(self._createSpool())
        spoolModel.displayName = "Renamed"
        database = SpoolModel._meta.database
        commit = database.commit

        def commitAndLoseTheConnection():
            commit()
            database.connection().close()

        with mock.patch.object(database, "commit", commitAndLoseTheConnection):
            savedDatabaseId = manager.saveSpool(spoolModel)

        self.assertEqual(savedDatabaseId, spoolModel.databaseId)
        self.assertEqual(manager.getLastSaveOutcome(), SAVE_OUTCOME_SAVED)
        self.assertEqual(self.clientMessages, [])
        self.assertEqual(manager.loadSpool(savedDatabaseId).displayName, "Renamed")


class TestErrorMessagePerThread(_DatabaseManagerTestCase):
    # A failed connect stores its error, and the caller reads it back afterwards (the
    # connection test, dump export/import, scheme upgrade). Every
    # connect and close resets the stored error, so with one value for all threads another
    # request cleared or replaced it in between.

    ACCESS_DENIED = "Access denied. Check the user name and password."

    def _failConnects(self, exceptionForThisThread, exceptionForOtherThreads=None):
        # Only the connect fails, the database file is fine - so a thread that is not told
        # to fail really connects.
        database = self.databaseManager._getOrBuildBoundDatabase()
        realConnect = database.connect
        thisThread = threading.current_thread()

        def connect(*args, **kwargs):
            if threading.current_thread() is thisThread:
                raise exceptionForThisThread
            if exceptionForOtherThreads is not None:
                raise exceptionForOtherThreads
            return realConnect(*args, **kwargs)

        database.connect = connect
        self.addCleanup(delattr, database, "connect")

    def test_otherThreadsConnectDoesNotClearThisThreadsError(self):
        manager = self.databaseManager
        databaseId = self._createSpool()
        self._failConnects(peewee.OperationalError("Access denied for user"))

        self.assertFalse(manager.connectoToDatabase(sendErrorPopUp=False))
        self.assertIsNotNone(_runInOtherThread(lambda: manager.loadSpool(databaseId)))

        errorMessageDict = manager.getCurrentErrorMessageDict()
        self.assertIsNotNone(errorMessageDict)
        self.assertEqual(errorMessageDict["message"], self.ACCESS_DENIED)

    def test_otherThreadsErrorDoesNotReplaceThisThreadsError(self):
        manager = self.databaseManager
        self._failConnects(
            peewee.OperationalError("Access denied for user"),
            peewee.OperationalError("Connection refused"),
        )

        self.assertFalse(manager.connectoToDatabase(sendErrorPopUp=False))
        self.assertFalse(
            _runInOtherThread(lambda: manager.connectoToDatabase(sendErrorPopUp=False))
        )

        self.assertEqual(
            manager.getCurrentErrorMessageDict()["message"], self.ACCESS_DENIED
        )


class TestUnreachableDatabase(_DatabaseManagerTestCase):
    # The failed connect tells the user the reason. The query after it fails as well and
    # used to send a second popup, which only named a method.

    REASON = (
        "error",
        "connection problem",
        "The database server could not be reached. Check the host name and port.",
    )

    def setUp(self):
        super().setUp()
        self.databaseId = self._createSpool()
        self.clientMessages.clear()
        database = self.databaseManager._getOrBuildBoundDatabase()
        database.connect = mock.Mock(side_effect=peewee.OperationalError("Can't connect"))
        self.addCleanup(delattr, database, "connect")

    def test_aCallReportsTheReasonAndNothingElse(self):
        manager = self.databaseManager
        spool = SpoolModel(databaseId=self.databaseId, displayName="Changed")
        calls = {
            "loadSpool": (lambda: manager.loadSpool(self.databaseId), None),
            "countSpoolsByQuery": (manager.countSpoolsByQuery, None),
            "countAllSpools": (manager.countAllSpools, None),
            "loadCatalogVendors": (manager.loadCatalogVendors, set()),
            "saveSpool": (lambda: manager.saveSpool(spool), None),
            "deleteSpool": (lambda: manager.deleteSpool(self.databaseId), None),
        }
        for name, (call, answer) in calls.items():
            with self.subTest(name):
                self.clientMessages.clear()

                self.assertEqual(call(), answer)

                self.assertEqual(self.clientMessages, [self.REASON])

    def test_theListStillFailsInsteadOfLookingEmpty(self):
        # its query only runs once it is read; /loadSpoolsByQuery tells from that error
        # that the database is gone, None would pass for a database without spools
        spools = self.databaseManager.loadAllSpoolsByQuery()

        with self.assertRaises(peewee.OperationalError):
            list(spools)
        self.assertEqual(self.clientMessages, [self.REASON])

    def test_aFailedSaveIsADatabaseError(self):
        manager = self.databaseManager

        manager.saveSpool(SpoolModel(databaseId=self.databaseId, displayName="Changed"))

        self.assertEqual(manager.getLastSaveOutcome(), SAVE_OUTCOME_DATABASE_ERROR)


class TestFailingQuery(_DatabaseManagerTestCase):
    def test_anErrorOnAWorkingConnectionIsStillReported(self):
        broken = peewee.OperationalError("disk I/O error")

        with mock.patch.object(SpoolModel, "select", side_effect=broken):
            self.assertIsNone(self.databaseManager.countAllSpools())

        self.assertEqual(
            self.clientMessages,
            [
                (
                    "error",
                    "DatabaseManager",
                    "Database call error in method countAllSpools. "
                    "See OctoPrint.log for details!",
                )
            ],
        )


class TestAfterTheListWasRead(_DatabaseManagerTestCase):
    # The query of the list runs when it is read, after the database was closed, and
    # peewee connects again for that. Every thread of the web server kept such a
    # connection open: 25 per OctoPrint, and a PostgreSQL server allows 100.
    QUERY = {
        "selectedPageSize": "all",
        "sortColumn": "displayName",
        "sortOrder": "asc",
        "filterName": "",
    }

    def _call(self, route, **parameters):
        plugin = object.__new__(SpoolManagerAPI)
        plugin._databaseManager = self.databaseManager
        plugin._logger = logging.getLogger("test.connectionThreads")
        plugin._settings = mock.Mock()
        plugin._settings.global_get.return_value = "Workshop"
        with flask.Flask(__name__).test_request_context(
            query_string=dict(self.QUERY, **parameters)
        ):
            response = getattr(SpoolManagerAPI, route).__wrapped__(plugin)
            return response.get_data(as_text=True)

    def test_noConnectionStaysOpen(self):
        self._createSpool("Listed")

        for route, parameters, expected in (
            ("loadAllSpoolsByQuery", {}, '"Listed"'),
            ("exportInventoryReport", {"format": "csv"}, '"PLA"'),
        ):
            with self.subTest(route):
                self.assertIn(expected, self._call(route, **parameters))
                self.assertTrue(SpoolModel._meta.database.is_closed())


class TestDeleteSpool(_DatabaseManagerTestCase):
    def test_aSpoolIsDeletedOnce(self):
        databaseId = self._createSpool()

        self.assertIs(self.databaseManager.deleteSpool(databaseId), True)
        self.assertIs(self.databaseManager.deleteSpool(databaseId), False)

        self.assertIsNone(self.databaseManager.loadSpool(databaseId))
        self.assertEqual(self.clientMessages, [])

    def test_aFailureNamesTheSpoolAndKeepsIt(self):
        databaseId = self._createSpool()
        locked = peewee.OperationalError("database is locked")

        with mock.patch.object(SpoolModel, "delete_by_id", side_effect=locked):
            self.assertIsNone(self.databaseManager.deleteSpool(databaseId))

        self.assertIsNotNone(self.databaseManager.loadSpool(databaseId))
        self.assertEqual(
            self.clientMessages,
            [
                (
                    "error",
                    "Spool-DatabaseManager",
                    f"Could not delete the spool ('{databaseId}') from the database. "
                    "See OctoPrint.log for details!",
                )
            ],
        )


if __name__ == "__main__":
    unittest.main()
