# Tests for the Storage tab's admin actions on a database other than the active one: CSV
# export and import, delete, copy, the .db restore, and the scheme upgrade.
#
# These used to switch the active database settings for the duration of the action. The
# settings apply to the whole process, so every other request of the instance - the
# sidebar, the spool dialog, the usage a finishing print books - went to the other
# database in the meantime. The probe below stands in for such a request: another thread
# loads spool 1 while the action is under way, and has to get the active database's spool
# 1, not the other database's.
#
# "external" is a second SQLite file here - MySQL is not available to the tests. Every
# connection the manager builds for useExternal=True goes to that file. Both files hold a
# spool 1, with names that tell them apart.
#
# Run with:  python -m pytest --import-mode=importlib \
#                octoprint_SpoolManagerExtended/test/test_AdminDatabaseOperations.py

import logging
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import flask
from peewee import OperationalError, SqliteDatabase

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI
from octoprint_SpoolManagerExtended.common import CSVExportImporter
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.DatabaseManager import (
    CURRENT_DATABASE_SCHEME_VERSION,
    MODELS,
    DatabaseManager,
)
from octoprint_SpoolManagerExtended.models.PluginMetaDataModel import (
    PluginMetaDataModel,
)
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel

# The package has the class under the name of the module.
databaseModule = sys.modules[DatabaseManager.__module__]

EXTERNAL_SETTINGS_JSON = {
    SettingsKeys.SETTINGS_KEY_DATABASE_USE_EXTERNAL: True,
    SettingsKeys.SETTINGS_KEY_DATABASE_TYPE: "mysql",
    SettingsKeys.SETTINGS_KEY_DATABASE_HOST: "external.invalid",
    SettingsKeys.SETTINGS_KEY_DATABASE_PORT: 3306,
    SettingsKeys.SETTINGS_KEY_DATABASE_NAME: "spoolmanager",
    SettingsKeys.SETTINGS_KEY_DATABASE_USER: "spoolmanager",
    SettingsKeys.SETTINGS_KEY_DATABASE_PASSWORD: "",
}

_app = flask.Flask(__name__)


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


def _createDatabaseFile(path, displayNames):
    database = SqliteDatabase(path)
    with database.bind_ctx(MODELS):
        database.create_tables(MODELS)
        PluginMetaDataModel.create(
            key=PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION,
            value=CURRENT_DATABASE_SCHEME_VERSION,
        )
        for displayName in displayNames:
            SpoolModel.create(displayName=displayName, material="PLA")
    database.close()


def _query(path, sql):
    # straight through sqlite3, independent of any model binding
    connection = sqlite3.connect(path)
    try:
        rows = connection.execute(sql).fetchall()
        connection.commit()  # an UPDATE is rolled back on close otherwise
        return rows
    finally:
        connection.close()


def _setSchemeVersion(path, schemeVersion):
    _query(
        path,
        "UPDATE spo_pluginmetadatamodel SET value = '"
        + str(schemeVersion)
        + "' WHERE key = '"
        + PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
        + "'",
    )


def _schemeVersion(path):
    return _query(
        path,
        "SELECT value FROM spo_pluginmetadatamodel WHERE key = '"
        + PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
        + "'",
    )[0][0]


def _makeOutdated(path, schemeVersion):
    # what an older scheme looks like to a read: the version row and a column added since
    _setSchemeVersion(path, schemeVersion)
    _query(path, "ALTER TABLE spo_spoolmodel DROP COLUMN dryingTemperature")


def _displayNames(path):
    return sorted(
        row[0] for row in _query(path, "SELECT displayName FROM spo_spoolmodel")
    )


def _integrityCheck(path):
    return _query(path, "PRAGMA integrity_check")[0][0]


class _FakeSettings:
    def __init__(self):
        self.values = {SettingsKeys.SETTINGS_KEY_SELECTED_SPOOLS_DATABASE_IDS: [1]}

    def get(self, keys):
        return self.values.get(keys[0])

    def get_int(self, keys):
        return int(self.get(keys))

    def set(self, keys, value):
        self.values[keys[0]] = value

    def save(self):
        pass


class _FakePlugin:
    """Runs the real endpoints and helpers."""

    exportSpoolsData = SpoolManagerAPI.exportSpoolsData.__wrapped__
    deleteDatabase = SpoolManagerAPI.deleteDatabase.__wrapped__
    copyDatabase = SpoolManagerAPI.copyDatabase.__wrapped__
    testDatabaseConnection = SpoolManagerAPI.testDatabaseConnection.__wrapped__
    downloadDatabase = SpoolManagerAPI.downloadDatabase.__wrapped__
    upgradeDatabaseScheme = SpoolManagerAPI.upgradeDatabaseScheme.__wrapped__
    _processCSVUploadAsync = SpoolManagerAPI._processCSVUploadAsync
    _importParsedSpools = SpoolManagerAPI._importParsedSpools
    _buildDatabaseSettingsFromJson = SpoolManagerAPI._buildDatabaseSettingsFromJson
    _getValueFromJSONOrNone = SpoolManagerAPI._getValueFromJSONOrNone
    _resetSelectedSpools = SpoolManagerAPI._resetSelectedSpools
    _applyDatabaseSettings = SpoolmanagerPlugin._applyDatabaseSettings
    _buildDatabaseSettingsFromPluginSettings = (
        SpoolmanagerPlugin._buildDatabaseSettingsFromPluginSettings
    )

    def __init__(self, databaseManager):
        self._databaseManager = databaseManager
        self._settings = _FakeSettings()
        self._logger = logging.getLogger("test.adminDatabase.plugin")

    def get_plugin_data_folder(self):
        return self._databaseManager.getDatabaseSettings().baseFolder

    def _sendDataToClient(self, payload):
        pass

    def update_temp_offsets(self):
        pass

    def selectedSpoolIds(self):
        return self._settings.values[
            SettingsKeys.SETTINGS_KEY_SELECTED_SPOOLS_DATABASE_IDS
        ]


class _TwoDatabasesTestCase(unittest.TestCase):
    externalIsActive = False

    def setUp(self):
        # The endpoints require OctoPrint's settings permission; grant it here.
        permissions = mock.patch(
            "octoprint_SpoolManagerExtended.api.SpoolManagerAPI.Permissions"
        )
        self.addCleanup(permissions.stop)
        permissions.start().SETTINGS.can.return_value = True

        self.baseFolder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.baseFolder, True)
        self.localFile = DatabaseManager.buildDefaultDatabaseFileLocation(self.baseFolder)
        self.externalFile = os.path.join(self.baseFolder, "external.db")
        _createDatabaseFile(self.localFile, ["local-1"])
        _createDatabaseFile(self.externalFile, ["external-1"])

        settings = DatabaseManager.DatabaseSettings()
        settings.baseFolder = self.baseFolder
        settings.useExternal = self.externalIsActive
        settings.type = EXTERNAL_SETTINGS_JSON[SettingsKeys.SETTINGS_KEY_DATABASE_TYPE]
        settings.host = EXTERNAL_SETTINGS_JSON[SettingsKeys.SETTINGS_KEY_DATABASE_HOST]
        settings.port = EXTERNAL_SETTINGS_JSON[SettingsKeys.SETTINGS_KEY_DATABASE_PORT]
        settings.name = EXTERNAL_SETTINGS_JSON[SettingsKeys.SETTINGS_KEY_DATABASE_NAME]
        settings.user = EXTERNAL_SETTINGS_JSON[SettingsKeys.SETTINGS_KEY_DATABASE_USER]
        settings.password = ""

        self.databaseManager = DatabaseManager(
            logging.getLogger("test.adminDatabase"), False
        )
        self._routeExternalToFile()
        self.databaseManager.initDatabase(settings, lambda *args: None)
        self.addCleanup(self.databaseManager.closeDatabase)
        self.plugin = _FakePlugin(self.databaseManager)
        self.probes = []

    def _routeExternalToFile(self):
        manager = self.databaseManager
        buildLocal = manager._buildDatabaseConnection
        externalFile = self.externalFile

        def build(databaseSettings=None):
            if databaseSettings is None:
                databaseSettings = manager._databaseSettings
            if databaseSettings.useExternal:
                return SqliteDatabase(externalFile)
            return buildLocal(databaseSettings)

        manager._buildDatabaseConnection = build

    def _probeFromOtherThread(self):
        # what any other request of the instance gets right now for spool 1
        spool = _runInOtherThread(lambda: self.databaseManager.loadSpool(1))
        self.probes.append(None if spool is None else spool.displayName)

    def _probeBefore(self, methodName):
        # a method old and new code both call while the action is under way
        original = getattr(self.databaseManager, methodName)

        def probing(*args, **kwargs):
            self._probeFromOtherThread()
            return original(*args, **kwargs)

        setattr(self.databaseManager, methodName, probing)

    def _writeCsv(self, displayNames):
        spools = []
        for displayName in displayNames:
            spool = SpoolModel()
            spool.displayName = displayName
            spool.material = "PETG"
            spools.append(spool)
        path = os.path.join(self.baseFolder, "import.csv")
        with open(path, "w", encoding="utf-8") as csvFile:
            for line in CSVExportImporter.transform2CSV(spools):
                csvFile.write(line)
        return path

    def _importCsv(self, displayNames, importMode, importUseExternal, onStatus=None):
        statuses = []

        def sendStatus(
            importStatus, lineNumber, backupFilePath, message, errors, **result
        ):
            statuses.append((importStatus, message, list(errors)))
            if onStatus is not None:
                onStatus(importStatus)

        self.plugin._processCSVUploadAsync(
            self._writeCsv(displayNames),
            importMode,
            importUseExternal,
            self.databaseManager,
            sendStatus,
            logging.getLogger("test.adminDatabase.csv"),
        )
        return statuses


class TestExport(_TwoDatabasesTestCase):
    def test_exportReadsTheOtherDatabaseWithoutSwitching(self):
        self._probeBefore("loadAllSpoolsByQuery")

        with _app.test_request_context("/?instance=external"):
            response = self.plugin.exportSpoolsData("CSV")
            csvText = response.get_data(as_text=True)

        self.assertEqual(self.probes, ["local-1"])
        self.assertIn("external-1", csvText)
        self.assertNotIn("local-1", csvText)


class TestFailedExport(_TwoDatabasesTestCase):
    # The live case: exporting the internal database while an external one is active, the
    # internal file on an older scheme. The read failed, the switch back was skipped, and
    # the instance stayed on the internal database until the next restart.
    externalIsActive = True

    def test_failedExportLeavesTheActiveDatabaseAlone(self):
        _query(self.localFile, "ALTER TABLE spo_spoolmodel DROP COLUMN dryingTemperature")

        with _app.test_request_context("/?instance=internal"):
            try:
                response = self.plugin.exportSpoolsData("CSV")
            except Exception:
                response = None  # escaped the endpoint

        self.assertTrue(self.databaseManager.getDatabaseSettings().useExternal)
        self.assertEqual(self.databaseManager.loadSpool(1).displayName, "external-1")
        self.assertIsNotNone(response)
        self.assertEqual(response.status_code, 500)

    # The message has to tell the outdated scheme apart from any other failed read. The
    # scheme version 9 is one no other part of the message can produce, and a read that
    # fails on a current scheme must not be blamed on the scheme.
    def test_outdatedSchemeIsNamedWithTheSwitchToIt(self):
        _makeOutdated(self.localFile, 9)

        with _app.test_request_context("/?instance=internal"):
            response = self.plugin.exportSpoolsData("CSV")
            message = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 500)
        self.assertIn("internal database is on scheme version 9,", message)
        self.assertIn(
            "older than version " + str(CURRENT_DATABASE_SCHEME_VERSION), message
        )
        # not the database in use: the upgrade would work on the external one
        self.assertIn("select 'Use local SQLite3 database'", message)
        self.assertIn("then upgrade it there", message)

    def test_failureOnACurrentSchemeKeepsTheGenericMessage(self):
        _query(self.localFile, "ALTER TABLE spo_spoolmodel DROP COLUMN dryingTemperature")

        with _app.test_request_context("/?instance=internal"):
            response = self.plugin.exportSpoolsData("CSV")
            message = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            message,
            "Could not export the spools. See the OctoPrint log for details.",
        )


class TestOutdatedActiveDatabaseExport(_TwoDatabasesTestCase):
    def test_outdatedSchemeOfTheDatabaseInUsePointsAtTheUpgradeOnly(self):
        _makeOutdated(self.localFile, 9)

        with _app.test_request_context("/?instance=internal"):
            response = self.plugin.exportSpoolsData("CSV")
            message = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 500)
        self.assertIn("internal database is on scheme version 9,", message)
        self.assertIn("Upgrade it in the Storage tab", message)
        self.assertNotIn("select '", message)


class TestCsvImport(_TwoDatabasesTestCase):
    def test_importIntoTheOtherDatabaseWithoutSwitching(self):
        def probeOnce(importStatus):
            if importStatus == "running" and not self.probes:
                self._probeFromOtherThread()

        statuses = self._importCsv(
            ["imported-1", "imported-2"],
            SettingsKeys.KEY_IMPORTCSV_MODE_APPEND,
            True,
            probeOnce,
        )

        self.assertEqual(self.probes, ["local-1"])
        self.assertEqual(statuses[-1][0], "finished")
        self.assertEqual(statuses[-1][2], [])
        self.assertEqual(
            _displayNames(self.externalFile),
            ["external-1", "imported-1", "imported-2"],
        )
        self.assertEqual(_displayNames(self.localFile), ["local-1"])

    def test_replacingTheOtherDatabaseKeepsTheSelection(self):
        # the selection holds ids of the active database, which the import does not touch
        self._importCsv(["imported-1"], SettingsKeys.KEY_IMPORTCSV_MODE_REPLACE, True)

        self.assertEqual(self.plugin.selectedSpoolIds(), [1])
        self.assertEqual(_displayNames(self.externalFile), ["imported-1"])
        self.assertEqual(_displayNames(self.localFile), ["local-1"])

    def test_replacingTheActiveDatabaseResetsTheSelection(self):
        statuses = self._importCsv(
            ["imported-1"], SettingsKeys.KEY_IMPORTCSV_MODE_REPLACE, False
        )

        self.assertEqual(statuses[-1][2], [])
        self.assertEqual(self.plugin.selectedSpoolIds(), [])
        self.assertEqual(_displayNames(self.localFile), ["imported-1"])
        self.assertEqual(_displayNames(self.externalFile), ["external-1"])

    def test_failedImportStoresNothingAndSaysSo(self):
        def failingInsert(*args, **kwargs):
            raise RuntimeError("simulated write failure")

        self.databaseManager.insertSpools = failingInsert

        statuses = self._importCsv(
            ["imported-1"], SettingsKeys.KEY_IMPORTCSV_MODE_APPEND, True
        )

        self.assertEqual(statuses[-1][0], "finished")
        self.assertNotEqual(statuses[-1][2], [])
        self.assertEqual(_displayNames(self.externalFile), ["external-1"])

    def test_insertSpoolsIsAllOrNothing(self):
        spools = []
        for displayName in ("imported-1", "imported-2"):
            spool = SpoolModel()
            spool.displayName = displayName
            spool.material = "PETG"
            spools.append(spool)

        def failOnSecond(count):
            if count == 2:
                raise RuntimeError("simulated failure after the second insert")

        externalSettings = self.databaseManager.getDatabaseSettings()
        externalSettings.useExternal = True
        with self.assertRaises(RuntimeError):
            self.databaseManager.insertSpools(spools, externalSettings, failOnSecond)

        self.assertEqual(_displayNames(self.externalFile), ["external-1"])


class TestDelete(_TwoDatabasesTestCase):
    def test_deleteExternalWithoutSwitching(self):
        self._probeBefore("_createDatabaseTables")

        with _app.test_request_context("/", method="POST", json=EXTERNAL_SETTINGS_JSON):
            self.plugin.deleteDatabase("external")

        self.assertEqual(self.probes, ["local-1"])
        self.assertEqual(_displayNames(self.externalFile), [])
        self.assertEqual(
            _query(self.externalFile, "SELECT value FROM spo_pluginmetadatamodel"),
            [(str(CURRENT_DATABASE_SCHEME_VERSION),)],
        )
        self.assertEqual(_displayNames(self.localFile), ["local-1"])

    def test_deleteAnswersWithTheNumberOfDeletedSpools(self):
        with _app.test_request_context("/", method="POST", json=EXTERNAL_SETTINGS_JSON):
            answers = [
                self.plugin.deleteDatabase("external").get_json()["metadata"]
                for _ in range(2)
            ]

        self.assertEqual([answer["deletedSpoolCount"] for answer in answers], [1, 0])


class TestDeleteInternalWithExternalActive(_TwoDatabasesTestCase):
    # The "internal" delete button follows the unsaved radio choice in the Storage tab, so
    # it can be pressed while an external database is active.
    externalIsActive = True

    def test_deleteInternalEmptiesTheLocalFileNotTheActiveDatabase(self):
        localJson = dict(EXTERNAL_SETTINGS_JSON)
        localJson[SettingsKeys.SETTINGS_KEY_DATABASE_USE_EXTERNAL] = False

        with _app.test_request_context("/", method="POST", json=localJson):
            self.plugin.deleteDatabase("internal")

        self.assertEqual(_displayNames(self.externalFile), ["external-1"])
        self.assertEqual(_displayNames(self.localFile), [])

    def test_deleteInternalCountsTheSpoolsOfTheLocalFile(self):
        _query(self.externalFile, "DELETE FROM spo_spoolmodel")

        with _app.test_request_context("/", method="POST", json={}):
            answer = self.plugin.deleteDatabase("internal").get_json()

        self.assertEqual(answer["metadata"]["deletedSpoolCount"], 1)


class TestCopy(_TwoDatabasesTestCase):
    def _copy(self):
        with _app.test_request_context("/", method="POST", json=EXTERNAL_SETTINGS_JSON):
            return self.plugin.copyDatabase().get_json()["metadata"]

    def test_copyWithoutSwitching(self):
        _query(self.externalFile, "DELETE FROM spo_spoolmodel")
        self._probeBefore("_createDatabaseTables")

        result = self._copy()

        self.assertEqual(self.probes, ["local-1"])
        self.assertEqual(result, {"success": True, "copySpoolCount": 1})
        self.assertEqual(_displayNames(self.externalFile), ["local-1"])
        self.assertEqual(_displayNames(self.localFile), ["local-1"])

    def test_copiedSpoolsKeepTheirNumbers(self):
        # Printed QR codes, written tags and the selected spools refer to them.
        _query(self.externalFile, "DELETE FROM spo_spoolmodel")
        _query(self.localFile, "UPDATE spo_spoolmodel SET databaseId = 47")

        self._copy()

        self.assertEqual(
            _query(self.externalFile, "SELECT databaseId FROM spo_spoolmodel"), [(47,)]
        )

    def test_newSpoolsGetNumbersAfterTheCopiedOnes(self):
        # PostgreSQL has to be told; no new spool could be saved after copying
        _query(self.externalFile, "DELETE FROM spo_spoolmodel")
        countedAtThatTime = []

        def advance(database):
            countedAtThatTime.append(SpoolModel.select().bind(database).count())

        with mock.patch.object(self.databaseManager, "_advanceIdSequence", advance):
            self._copy()

        self.assertEqual(countedAtThatTime, [1])

    def test_textIsCopiedWithoutNulCharacters(self):
        # PostgreSQL has none, and a single one stopped the whole copy
        _query(self.externalFile, "DELETE FROM spo_spoolmodel")
        _query(self.localFile, "UPDATE spo_spoolmodel SET noteText = 'a' || char(0)")

        self.assertTrue(self._copy()["success"])

        (note,) = _query(self.externalFile, "SELECT hex(noteText) FROM spo_spoolmodel")
        self.assertEqual(note, ("61",))

    def test_theSpoolsInTheExternalDatabaseAreNotReplaced(self):
        # Every other OctoPrint using the database would lose them.
        result = self._copy()

        self.assertEqual(result, {"success": False, "copySpoolCount": 0})
        self.assertEqual(_displayNames(self.externalFile), ["external-1"])

    def test_aTemplateInTheExternalDatabaseIsNotReplaced(self):
        _query(self.externalFile, "UPDATE spo_spoolmodel SET isTemplate = 1")

        self.assertFalse(self._copy()["success"])
        self.assertEqual(_displayNames(self.externalFile), ["external-1"])

    def test_spoolsWithoutASchemeVersionAreNotReplaced(self):
        # The connection test shows no numbers for such a database.
        _query(self.externalFile, "DROP TABLE spo_pluginmetadatamodel")

        self.assertFalse(self._copy()["success"])
        self.assertEqual(_displayNames(self.externalFile), ["external-1"])


class TestEmptyExternalDatabase(_TwoDatabasesTestCase):
    """A database that was just created on the server, still without tables."""

    def setUp(self):
        super().setUp()
        os.remove(self.externalFile)

    def _testConnection(self):
        with _app.test_request_context("/", method="PUT", json=EXTERNAL_SETTINGS_JSON):
            return self.plugin.testDatabaseConnection().get_json()["metadata"]

    def test_connectionTestSucceedsWithoutNumbers(self):
        metadata = self._testConnection()

        self.assertTrue(metadata["success"], metadata["errorMessage"])
        self.assertEqual(metadata["externalSchemeVersionFromDatabaseModel"], "-")
        self.assertEqual(metadata["externalSpoolItemCount"], "-")
        self.assertEqual(metadata["localSpoolItemCount"], 1)

    def test_localSpoolsCanBeCopiedIntoIt(self):
        with _app.test_request_context("/", method="POST", json=EXTERNAL_SETTINGS_JSON):
            self.plugin.copyDatabase()

        metadata = self._testConnection()
        self.assertEqual(
            metadata["externalSchemeVersionFromDatabaseModel"],
            str(CURRENT_DATABASE_SCHEME_VERSION),
        )
        self.assertEqual(metadata["externalSpoolItemCount"], 1)

    def test_deletingFindsNoSpoolsInIt(self):
        with _app.test_request_context("/", method="POST", json=EXTERNAL_SETTINGS_JSON):
            answer = self.plugin.deleteDatabase("external").get_json()

        self.assertEqual(answer["metadata"]["deletedSpoolCount"], 0)
        self.assertEqual(
            _schemeVersion(self.externalFile), str(CURRENT_DATABASE_SCHEME_VERSION)
        )


class TestSavingAnotherDatabase(_TwoDatabasesTestCase):
    """The settings are saved with a database that was not in use before."""

    def _save(self, **changes):
        self.plugin._settings.values.update(EXTERNAL_SETTINGS_JSON)
        self.plugin._settings.values.update(changes)
        self.plugin._applyDatabaseSettings()

    def _addSpool(self, displayName):
        self.databaseManager.saveSpool(SpoolModel(displayName=displayName))

    def test_aNewDatabaseCanBeUsedAtOnce(self):
        os.remove(self.externalFile)

        self._save()
        self._addSpool("new-1")

        self.assertEqual(_displayNames(self.externalFile), ["new-1"])
        self.assertEqual(
            _schemeVersion(self.externalFile), str(CURRENT_DATABASE_SCHEME_VERSION)
        )

    def test_theSpoolsOfADatabaseInUseElsewhereStay(self):
        self._save()

        self.assertEqual(_displayNames(self.externalFile), ["external-1"])
        self.assertEqual(self.databaseManager.loadSpool(1).displayName, "external-1")

    def test_spoolsWithoutASchemeVersionStay(self):
        _query(self.externalFile, "DROP TABLE spo_pluginmetadatamodel")

        self._save()

        self.assertEqual(_displayNames(self.externalFile), ["external-1"])

    def test_anUnreachableDatabaseIsSelectedAnyway(self):
        buildReachable = self.databaseManager._buildDatabaseConnection

        def build(databaseSettings=None):
            settings = databaseSettings or self.databaseManager._databaseSettings
            if settings.useExternal:
                return SqliteDatabase(os.path.join(self.baseFolder, "missing", "a.db"))
            return buildReachable(databaseSettings)

        self.databaseManager._buildDatabaseConnection = build

        self._save()

        self.assertTrue(self.databaseManager.getDatabaseSettings().useExternal)

    def test_theNextSaveCreatesTablesThatCouldNotBeCreated(self):
        # such as after the user got the right to do so on the server
        os.remove(self.externalFile)
        denied = OperationalError("permission denied")
        with mock.patch.object(DatabaseManager, "_createTables", side_effect=denied):
            self._save()

        self._save()
        self._addSpool("new-1")

        self.assertEqual(_displayNames(self.externalFile), ["new-1"])

    def test_theDatabaseInUseIsNotLookedAt(self):
        # Saving anything else in the settings must not wait for the database server.
        self._save()
        self.databaseManager._buildDatabaseConnection = mock.Mock()

        self._save()

        self.databaseManager._buildDatabaseConnection.assert_not_called()


class TestLookingAtADatabase(_TwoDatabasesTestCase):
    externalIsActive = True

    def test_aMissingLocalFileIsNotCreated(self):
        os.remove(self.localFile)

        metadata = self.databaseManager.loadDatabaseMetaInformations()

        self.assertFalse(os.path.exists(self.localFile))
        self.assertTrue(metadata["success"], metadata["errorMessage"])
        self.assertEqual(metadata["localSchemeVersionFromDatabaseModel"], "-")
        self.assertEqual(metadata["localSpoolItemCount"], "-")
        self.assertEqual(metadata["externalSpoolItemCount"], 1)
        self.assertEqual(metadata["localErrorMessage"], "")

    def _breakTheLocalFile(self):
        self.databaseManager.closeDatabase()
        with open(self.localFile, "wb") as localFile:
            localFile.write(b"not a database " * 100)

    def test_aBrokenLocalFileIsNoErrorOfTheExternalDatabase(self):
        self._breakTheLocalFile()

        metadata = self.databaseManager.loadDatabaseMetaInformations()

        self.assertTrue(metadata["success"])
        self.assertEqual(metadata["errorMessage"], "")
        self.assertEqual(metadata["externalErrorMessage"], "")
        self.assertEqual(
            metadata["localErrorMessage"],
            "Could not connect to the database. Check the connection settings.",
        )
        self.assertEqual(metadata["externalSpoolItemCount"], 1)

    def test_aBrokenLocalFileFailsTheTestOfTheLocalDatabase(self):
        self._breakTheLocalFile()

        metadata = self.databaseManager.loadDatabaseMetaInformations(
            self.databaseManager.getLocalDatabaseSettings()
        )

        self.assertFalse(metadata["success"])
        self.assertEqual(
            metadata["errorMessage"],
            "Could not connect to the database. Check the connection settings.",
        )
        self.assertEqual(metadata["localErrorMessage"], metadata["errorMessage"])
        self.assertEqual(metadata["externalErrorMessage"], "")

    def test_anUnreachableExternalDatabaseIsNoErrorOfTheLocalOne(self):
        with mock.patch.object(
            self.databaseManager,
            "_readMetaInformations",
            side_effect=[("14", 1), OSError("unreachable")],
        ):
            metadata = self.databaseManager.loadDatabaseMetaInformations()

        self.assertFalse(metadata["success"])
        self.assertEqual(metadata["localErrorMessage"], "")
        self.assertNotEqual(metadata["externalErrorMessage"], "")
        self.assertEqual(metadata["externalErrorMessage"], metadata["errorMessage"])


class TestSilentServer(unittest.TestCase):
    """A port that accepts the connection but never answers."""

    def _askSilentServer(self, databaseType, ask):
        manager = DatabaseManager(logging.getLogger("test.adminDatabase"), False)
        settings = DatabaseManager.DatabaseSettings()
        settings.fileLocation = "missing.db"
        settings.useExternal = True
        settings.type = databaseType
        settings.host = "127.0.0.1"
        settings.name = settings.user = settings.password = "spoolmanager"
        manager.assignNewDatabaseSettings(settings)
        answers = []
        # psycopg2 waits for whole seconds only, and never less than two
        limits = {
            "CONNECT_TIMEOUT": 2,
            "READ_TIMEOUT": 0.2,
            "LOOK_CONNECT_TIMEOUT": 2,
            "LOOK_READ_TIMEOUT": 0.2,
        }
        with socket.create_server(("127.0.0.1", 0)) as silent:
            settings.port = silent.getsockname()[1]
            with mock.patch.multiple(databaseModule, **limits):
                thread = threading.Thread(
                    target=lambda: answers.append(ask(manager, settings)), daemon=True
                )
                thread.start()
                thread.join(10)
                self.assertFalse(thread.is_alive(), "still waiting")
        return answers[0]

    def test_theConnectionTestGivesUp(self):
        for databaseType in ("mysql", "postgres"):
            with self.subTest(databaseType):
                metadata = self._askSilentServer(
                    databaseType, DatabaseManager.loadDatabaseMetaInformations
                )

                self.assertFalse(metadata["success"])
                self.assertEqual(
                    metadata["errorMessage"],
                    "The database server did not answer in time.",
                )

    def test_everyOtherConnectionGivesUp(self):
        # The start of OctoPrint and the end of a print waited for such a server for ever.
        for databaseType in ("mysql", "postgres"):
            with self.subTest(databaseType):
                self.assertIsNone(
                    self._askSilentServer(databaseType, DatabaseManager.readSchemeVersion)
                )

    def test_savingTheSettingsGivesUp(self):
        self._askSilentServer("mysql", DatabaseManager.createMissingTables)


class TestRestore(_TwoDatabasesTestCase):
    def test_replaceRestoreWaitsForAnotherConnectionsTransaction(self):
        # A plain file copy went underneath the other connection: its commit afterwards
        # wrote its pages into the restored file.
        manager = self.databaseManager
        uploadedFile = os.path.join(self.baseFolder, "uploaded.db")
        _createDatabaseFile(uploadedFile, ["uploaded-1", "uploaded-2", "uploaded-3"])
        writing = threading.Event()

        def writeSlowly():
            manager.connectoToDatabase()
            try:
                with SpoolModel._meta.database.atomic():
                    SpoolModel.create(displayName="writer-1", material="PLA")
                    writing.set()
                    time.sleep(1.0)
            finally:
                manager.closeDatabase()

        writer = threading.Thread(target=writeSlowly)
        writer.start()
        self.assertTrue(writing.wait(5))

        result = manager.restoreFromSQLiteFile(
            uploadedFile, SettingsKeys.KEY_IMPORTCSV_MODE_REPLACE
        )
        writer.join()

        self.assertTrue(result["success"], result["errorMessage"])
        self.assertEqual(_integrityCheck(self.localFile), "ok")
        self.assertEqual(
            _displayNames(self.localFile), ["uploaded-1", "uploaded-2", "uploaded-3"]
        )


class TestCopiesOfTheLocalFile(_TwoDatabasesTestCase):
    def test_backupIsACompleteCopy(self):
        backupPath = self.databaseManager.backupDatabaseFile()

        self.assertIn(
            "-backup-V" + str(CURRENT_DATABASE_SCHEME_VERSION) + "-",
            os.path.basename(backupPath),
        )
        self.assertEqual(_integrityCheck(backupPath), "ok")
        self.assertEqual(_displayNames(backupPath), ["local-1"])

    def test_downloadIsACompleteCopy(self):
        with _app.test_request_context("/"):
            response = self.plugin.downloadDatabase()
            response.direct_passthrough = False
            content = response.get_data()

        snapshotPath = os.path.join(self.baseFolder, "download.db")
        with open(snapshotPath, "wb") as snapshotFile:
            snapshotFile.write(content)
        self.assertEqual(_integrityCheck(snapshotPath), "ok")
        self.assertEqual(_displayNames(snapshotPath), ["local-1"])


class _SchemeUpgradeTestCase(_TwoDatabasesTestCase):
    # The Storage tab's 'Upgrade database scheme' button. The upgrade always works on the
    # database in use, while the button follows the radio - saved or not. The two files
    # get different old versions, so the fromVersion of an upgrade tells which one it
    # read. The migrations are replaced by a recorder: which database gets upgraded is
    # under test here, what a migration does is covered elsewhere.
    LOCAL_VERSION = CURRENT_DATABASE_SCHEME_VERSION - 2
    EXTERNAL_VERSION = CURRENT_DATABASE_SCHEME_VERSION - 1

    def setUp(self):
        super().setUp()
        _setSchemeVersion(self.localFile, self.LOCAL_VERSION)
        _setSchemeVersion(self.externalFile, self.EXTERNAL_VERSION)
        self.upgrades = []
        self.databaseManager._upgradeDatabase = lambda fromVersion, toVersion: (
            self.upgrades.append((fromVersion, toVersion))
        )

    def _pressUpgrade(self, payload):
        with _app.test_request_context("/", method="PUT", json=payload):
            return self.plugin.upgradeDatabaseScheme().get_json()["result"]

    def assertNothingUpgraded(self):
        self.assertEqual(self.upgrades, [])
        self.assertEqual(_schemeVersion(self.localFile), str(self.LOCAL_VERSION))
        self.assertEqual(_schemeVersion(self.externalFile), str(self.EXTERNAL_VERSION))


class TestSchemeUpgradeWithExternalActive(_SchemeUpgradeTestCase):
    externalIsActive = True

    # The live case: the local radio selected, not saved. The frontend downloads the local
    # .db file as the backup and sends backupDownloaded - and the old endpoint then ran
    # the upgrade on the external database, with no dump taken.
    def test_localSelectionDoesNotUpgradeTheExternalDatabase(self):
        self.databaseManager._isExternalMySQL = lambda: True

        result = self._pressUpgrade({"backupDownloaded": True, "useExternal": False})

        self.assertFalse(result["success"])
        self.assertIn("that is the external database", result["errorMessage"])
        self.assertIn("Save the storage settings first", result["errorMessage"])
        self.assertNothingUpgraded()

    def test_metadataNamesTheDatabaseInUseNotTheSelection(self):
        # the connection test passes the unsaved selection - the local database here
        localSelection = self.databaseManager.getLocalDatabaseSettings()

        self.assertEqual(
            self.databaseManager.loadDatabaseMetaInformations()["activeDatabase"],
            "external",
        )
        self.assertEqual(
            self.databaseManager.loadDatabaseMetaInformations(localSelection)[
                "activeDatabase"
            ],
            "external",
        )


class TestSchemeUpgradeWithLocalActive(_SchemeUpgradeTestCase):
    def test_externalSelectionDoesNotUpgradeTheLocalDatabase(self):
        result = self._pressUpgrade({"backupDownloaded": True, "useExternal": True})

        self.assertFalse(result["success"])
        self.assertIn("that is the local database", result["errorMessage"])
        self.assertNothingUpgraded()

    def test_matchingSelectionUpgradesTheDatabaseInUse(self):
        result = self._pressUpgrade({"backupDownloaded": True, "useExternal": False})

        self.assertTrue(result["success"])
        self.assertEqual(result["fromVersion"], self.LOCAL_VERSION)
        self.assertEqual(
            self.upgrades, [(self.LOCAL_VERSION, CURRENT_DATABASE_SCHEME_VERSION)]
        )

    def test_withoutSelectionTheDatabaseInUseIsUpgraded(self):
        result = self._pressUpgrade({"backupDownloaded": True})

        self.assertTrue(result["success"])
        self.assertEqual(
            self.upgrades, [(self.LOCAL_VERSION, CURRENT_DATABASE_SCHEME_VERSION)]
        )

    def test_metadataNamesTheDatabaseInUse(self):
        self.assertEqual(
            self.databaseManager.loadDatabaseMetaInformations()["activeDatabase"],
            "internal",
        )


if __name__ == "__main__":
    unittest.main()
