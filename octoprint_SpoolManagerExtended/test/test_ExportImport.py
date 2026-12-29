"""The routes behind the "Export / Import" tab: names, backups, limits and failures."""

import logging
import os
import re
import sqlite3
from unittest import mock

import flask
from test_AdminDatabaseOperations import (
    _createDatabaseFile,
    _displayNames,
    _query,
    _schemeVersion,
    _setSchemeVersion,
    _TwoDatabasesTestCase,
)

import octoprint_SpoolManagerExtended as plugin_module
from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI
from octoprint_SpoolManagerExtended.common import FileNames
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.DatabaseManager import (
    CURRENT_DATABASE_SCHEME_VERSION,
    DatabaseManager,
)

_app = flask.Flask(__name__)

APPEND = SettingsKeys.KEY_IMPORTCSV_MODE_APPEND
REPLACE = SettingsKeys.KEY_IMPORTCSV_MODE_REPLACE
STAMP = r"\d{8}-\d{4}"


def file_name(response):
    disposition = response.headers["Content-Disposition"]
    return re.search(r"filename=\"?([^\";]+)", disposition).group(1)


def spool_row(databaseId, displayName):
    return (
        "INSERT INTO `spo_spoolmodel` (`databaseId`, `displayName`) "
        f"VALUES ({databaseId}, '{displayName}');"
    )


def dump_of(*rows, schemeVersion=CURRENT_DATABASE_SCHEME_VERSION, spoolCount=None):
    count = len(rows) if spoolCount is None else spoolCount
    return "\n".join(
        [
            DatabaseManager.SQL_DUMP_MARKER,
            f"-- schemeVersion: {schemeVersion}",
            f"{DatabaseManager.SQL_DUMP_SPOOL_COUNT}{count}",
            *rows,
        ]
    )


class _RoutesTestCase(_TwoDatabasesTestCase):
    def setUp(self):
        super().setUp()
        plugin = self.plugin
        for name in (
            "sampleCSV",
            "importSpoolData",
            "createImportBackup",
            "createDatabaseBackup",
            "downloadDatabaseBackup",
            "exportDatabaseDump",
            "importDatabaseDump",
            "importDatabaseFile",
        ):
            method = getattr(SpoolManagerAPI, name)
            method = getattr(method, "__wrapped__", method)
            setattr(plugin, name, method.__get__(plugin))
        for name in (
            "_isExternalMySQLConfigured",
            "_refusedWhilePrinting",
            "_uploadedFile",
        ):
            setattr(plugin, name, getattr(SpoolManagerAPI, name).__get__(plugin))
        plugin._settings.global_get = lambda keys: "path"
        plugin._sendCSVUploadStatusToClient = mock.Mock()
        plugin._printer = mock.Mock()
        self.setPrinterState()

    def setPrinterState(self, state=None):
        for name in (
            "is_printing",
            "is_paused",
            "is_pausing",
            "is_resuming",
            "is_cancelling",
            "is_finishing",
        ):
            getattr(self.plugin._printer, name).return_value = name == state

    def call(self, route, query="", **form):
        arguments = {"method": "POST", "data": form} if form else {}
        with _app.test_request_context("/?" + query, **arguments):
            response = _app.make_response(getattr(self.plugin, route)())
            response.direct_passthrough = False
            response.get_data()
            return response

    def upload(self, content, name="upload.bin"):
        path = os.path.join(self.baseFolder, name)
        with open(path, "wb") as uploaded:
            uploaded.write(
                content.encode("utf-8") if isinstance(content, str) else content
            )
        return path


class TestFileNames(_RoutesTestCase):
    def test_exports_say_what_they_hold(self):
        with _app.test_request_context("/"):
            csvExport = self.plugin.exportSpoolsData("CSV")
        self.assertRegex(
            file_name(csvExport), f"^SpoolManagerExtended-spools-{STAMP}\\.csv$"
        )
        self.assertRegex(
            file_name(self.call("downloadDatabase")),
            f"^SpoolManagerExtended-database-{STAMP}\\.db$",
        )
        self.assertEqual(
            file_name(self.call("sampleCSV")), "SpoolManagerExtended-spools-example.csv"
        )

    def test_without_a_database_the_one_in_use_is_exported(self):
        with _app.test_request_context("/"):
            text = self.plugin.exportSpoolsData("CSV").get_data(as_text=True)

        self.assertIn("local-1", text)
        self.assertNotIn("external-1", text)

    def test_a_backup_before_an_upgrade_keeps_the_scheme_in_its_name(self):
        backup = self.call("createDatabaseBackup").get_json()["backupFileName"]

        response = self.call(
            "downloadDatabaseBackup", f"fileName={backup}&purpose=upgrade"
        )

        self.assertRegex(
            file_name(response),
            "^SpoolManagerExtended-backup-before-upgrade-"
            f"V{CURRENT_DATABASE_SCHEME_VERSION}-{STAMP}\\.db$",
        )

    def test_a_used_name_gets_a_number(self):
        open(os.path.join(self.baseFolder, "a.sql"), "w").close()
        open(os.path.join(self.baseFolder, "a-2.sql"), "w").close()

        self.assertEqual(FileNames.unusedFileName(self.baseFolder, "a.sql"), "a-3.sql")
        self.assertEqual(FileNames.unusedFileName(self.baseFolder, "b.sql"), "b.sql")


class TestImportBackup(_RoutesTestCase):
    def test_local_database(self):
        answer = self.call("createImportBackup").get_json()

        backup = answer["mandatoryBackupFile"]
        self.assertEqual(
            _displayNames(os.path.join(self.baseFolder, backup)), ["local-1"]
        )
        response = self.call(
            "downloadDatabaseBackup", f"fileName={backup}&purpose=import"
        )
        self.assertRegex(
            file_name(response),
            f"^SpoolManagerExtended-backup-before-import-{STAMP}\\.db$",
        )
        (csvBackup,) = answer["optionalBackupFiles"]
        self.assertRegex(
            csvBackup, f"^SpoolManagerExtended-backup-before-import-{STAMP}\\.csv$"
        )
        self.assertTrue(self.databaseManager._database.is_closed())

    def test_half_a_backup_does_not_pass_for_one(self):
        def fails(_source, target):
            with open(target, "wb") as half:
                half.write(b"half")
            raise sqlite3.OperationalError("simulated")

        before = set(os.listdir(self.baseFolder))
        with mock.patch.object(self.databaseManager, "_copySQLiteFile", fails):
            with self.assertRaises(sqlite3.OperationalError):
                self.databaseManager.backupDatabaseFile()

        self.assertEqual(set(os.listdir(self.baseFolder)), before)

    def test_a_change_within_the_same_minute_is_in_the_next_backup(self):
        first = self.call("createImportBackup").get_json()["mandatoryBackupFile"]
        same = self.call("createImportBackup").get_json()["mandatoryBackupFile"]
        path = os.path.join(self.baseFolder, first)
        # as if the backup was made a little earlier
        os.utime(path, (os.path.getmtime(path) - 5,) * 2)
        _query(self.localFile, "UPDATE spo_spoolmodel SET displayName = 'changed'")

        second = self.call("createImportBackup").get_json()["mandatoryBackupFile"]

        self.assertEqual(first, same)
        self.assertNotEqual(first, second)
        self.assertEqual(_displayNames(path), ["local-1"])
        self.assertEqual(
            _displayNames(os.path.join(self.baseFolder, second)), ["changed"]
        )


class TestImportBackupExternal(_RoutesTestCase):
    externalIsActive = True

    def test_dumps_never_overwrite_each_other(self):
        self.databaseManager.exportMySQLDatabaseDump = lambda: {
            "success": True,
            "dump": "-- Grün\n",
            "errorMessage": None,
        }

        first = self.call("createImportBackup").get_json()
        second = self.call("createImportBackup").get_json()

        self.assertRegex(
            first["mandatoryBackupFile"],
            f"^SpoolManagerExtended-backup-before-import-{STAMP}\\.sql$",
        )
        self.assertNotEqual(first["mandatoryBackupFile"], second["mandatoryBackupFile"])
        path = os.path.join(self.baseFolder, first["mandatoryBackupFile"])
        with open(path, encoding="utf-8") as dump:
            self.assertEqual(dump.read(), "-- Grün\n")

    def test_names_of_a_dump(self):
        self.databaseManager.exportMySQLDatabaseDump = lambda: {
            "success": True,
            "dump": dump_of(schemeVersion=12),
            "errorMessage": None,
        }

        self.assertRegex(
            file_name(self.call("exportDatabaseDump")),
            f"^SpoolManagerExtended-sql-dump-{STAMP}\\.sql$",
        )
        self.assertRegex(
            file_name(self.call("exportDatabaseDump", "purpose=upgrade")),
            f"^SpoolManagerExtended-backup-before-upgrade-V12-{STAMP}\\.sql$",
        )


class TestWhilePrinting(_RoutesTestCase):
    def test_nothing_is_imported(self):
        for state in ("is_printing", "is_paused", "is_resuming", "is_cancelling"):
            self.setPrinterState(state)
            for route in (
                "createImportBackup",
                "importSpoolData",
                "importDatabaseDump",
                "importDatabaseFile",
            ):
                with self.subTest(state=state, route=route):
                    response = self.call(route)
                    self.assertEqual(response.status_code, 409)
                    self.assertEqual(
                        response.get_data(as_text=True),
                        "Import is not possible while the printer is printing or paused.",
                    )


class TestCsvRoute(_RoutesTestCase):
    def runImport(self, **form):
        path = self.upload('"Spool Name"\n"imported"\n')
        with mock.patch("threading.Thread") as thread:
            response = self.call("importSpoolData", **{"file.path": path, **form})
        if response.status_code == 200:
            arguments = thread.call_args.kwargs
            arguments["target"](*arguments["args"])
        return response

    def test_an_unsaved_selection_does_not_move_the_import(self):
        self.runImport(importCSVMode=REPLACE, externalDatabaseGroup="true")

        self.assertEqual(_displayNames(self.localFile), ["imported"])
        self.assertEqual(_displayNames(self.externalFile), ["external-1"])

    def test_an_unknown_mode_is_refused(self):
        response = self.runImport(importCSVMode="everything")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(_displayNames(self.localFile), ["local-1"])


class TestAllOrNothing(_TwoDatabasesTestCase):
    def test_a_failed_replace_by_csv_keeps_the_spools(self):
        original = self.databaseManager._insertSpool
        calls = []

        def failsAtTheSecond(*args):
            calls.append(args)
            if len(calls) == 2:
                raise RuntimeError("simulated write failure")
            return original(*args)

        self.databaseManager._insertSpool = failsAtTheSecond

        statuses = self._importCsv(["new-1", "new-2"], REPLACE, False)

        self.assertEqual(
            statuses[-1][2],
            ["Could not import the spools. See the OctoPrint log for details."],
        )
        self.assertEqual(_displayNames(self.localFile), ["local-1"])
        self.assertEqual(self.plugin.selectedSpoolIds(), [1])

    def test_status_and_template_of_a_csv_are_kept(self):
        path = os.path.join(self.baseFolder, "import.csv")
        with open(path, "w", encoding="utf-8") as csvFile:
            csvFile.write(
                '"Spool Name","Active","Template"\n'
                '"a","yes","no"\n"b","no","-"\n"c","-","yes"\n'
            )
        self.plugin._processCSVUploadAsync(
            path,
            REPLACE,
            False,
            self.databaseManager,
            mock.Mock(),
            logging.getLogger("test"),
        )

        rows = _query(
            self.localFile, "SELECT displayName, isActive, isTemplate FROM spo_spoolmodel"
        )
        self.assertEqual(
            [(name, bool(active), bool(template)) for name, active, template in rows],
            [("a", True, False), ("b", False, False), ("c", True, True)],
        )

    def test_a_csv_does_not_go_into_an_outdated_database(self):
        _setSchemeVersion(self.localFile, 9)

        statuses = self._importCsv(["new-1"], REPLACE, False)

        self.assertIn("scheme version 9", statuses[-1][2][0])
        self.assertEqual(_displayNames(self.localFile), ["local-1"])


class TestDumpAllOrNothing(_TwoDatabasesTestCase):
    externalIsActive = True

    def test_a_dump_replaces_the_spools_and_keeps_their_numbers(self):
        result = self.databaseManager.importMySQLDatabaseDump(
            dump_of(spool_row(7, "a"), spool_row(9, "b")), "replace"
        )

        self.assertTrue(result["success"], result["errorMessage"])
        self.assertEqual(
            _query(
                self.externalFile, "SELECT databaseId, displayName FROM spo_spoolmodel"
            ),
            [(7, "a"), (9, "b")],
        )
        self.assertEqual(
            _schemeVersion(self.externalFile), str(CURRENT_DATABASE_SCHEME_VERSION)
        )

    def test_a_dump_that_was_cut_off_is_refused(self):
        dump = dump_of(spool_row(7, "a"), spool_row(9, "b"))

        result = self.databaseManager.importMySQLDatabaseDump(
            dump[: dump.rindex("VALUES") + 9], "replace"
        )

        self.assertFalse(result["success"])
        self.assertEqual(
            result["errorMessage"], "The dump file is incomplete. Export it again."
        )
        self.assertEqual(_displayNames(self.externalFile), ["external-1"])

    def refused(self, dump, mode="replace"):
        result = self.databaseManager.importMySQLDatabaseDump(dump, mode)

        self.assertFalse(result["success"])
        self.assertEqual(_displayNames(self.externalFile), ["external-1"])
        return result["errorMessage"]

    def test_a_dump_cut_off_between_two_spools_is_refused(self):
        for mode in (REPLACE, APPEND):
            with self.subTest(mode=mode):
                self.assertEqual(
                    self.refused(dump_of(spool_row(7, "a"), spoolCount=2), mode),
                    "The dump file is incomplete. Export it again.",
                )

    def test_a_dump_without_spools_deletes_none(self):
        self.assertEqual(
            self.refused(dump_of("SET NAMES utf8mb4;", spoolCount=0)),
            "The dump file holds no spools.",
        )

    def test_a_dump_of_an_older_version_without_the_count_is_taken(self):
        lines = dump_of(spool_row(7, "a")).split("\n")

        result = self.databaseManager.importMySQLDatabaseDump(
            "\n".join([*lines[:2], *lines[3:]]), "replace"
        )

        self.assertTrue(result["success"], result["errorMessage"])

    def test_a_dump_edited_on_windows_is_taken(self):
        dump = dump_of(spool_row(7, "a"), spool_row(9, "b"))

        result = self.databaseManager.importMySQLDatabaseDump(
            dump.replace("\n", "\r\n"), "replace"
        )

        self.assertTrue(result["success"], result["errorMessage"])
        self.assertEqual(_displayNames(self.externalFile), ["a", "b"])

    def test_a_database_of_another_scheme_version_is_not_touched(self):
        for version, advice in (
            (CURRENT_DATABASE_SCHEME_VERSION - 1, "Press 'Upgrade database scheme'"),
            (CURRENT_DATABASE_SCHEME_VERSION + 1, "Update the plugin first."),
        ):
            _setSchemeVersion(self.externalFile, version)
            for mode in (REPLACE, APPEND):
                with self.subTest(version=version, mode=mode):
                    self.assertIn(advice, self.refused(dump_of(spool_row(7, "a")), mode))
            self.assertEqual(_schemeVersion(self.externalFile), str(version))

    def test_a_dump_makes_missing_tables(self):
        os.remove(self.externalFile)

        result = self.databaseManager.importMySQLDatabaseDump(
            dump_of(spool_row(7, "a")), "replace"
        )

        self.assertTrue(result["success"], result["errorMessage"])
        self.assertEqual(_displayNames(self.externalFile), ["a"])
        self.assertEqual(
            _schemeVersion(self.externalFile), str(CURRENT_DATABASE_SCHEME_VERSION)
        )

    def test_a_line_separator_within_a_text_survives(self):
        name = "a;\u2028b\x85c"

        result = self.databaseManager.importMySQLDatabaseDump(
            dump_of(spool_row(7, name)), "replace"
        )

        self.assertTrue(result["success"], result["errorMessage"])
        self.assertEqual(_displayNames(self.externalFile), [name])

    def test_a_failed_dump_import_keeps_the_spools(self):
        with self.assertLogs("test.adminDatabase", logging.ERROR):
            result = self.databaseManager.importMySQLDatabaseDump(
                dump_of(spool_row(1, "a"), spool_row(1, "b")), "replace"
            )

        self.assertFalse(result["success"])
        self.assertEqual(
            result["errorMessage"],
            "Could not import the rows. See the OctoPrint log for details. "
            "The spools are as before.",
        )
        self.assertEqual(_displayNames(self.externalFile), ["external-1"])


class TestRestoreFile(_TwoDatabasesTestCase):
    def uploaded(self, schemeVersion=None):
        path = os.path.join(self.baseFolder, "uploaded.db")
        _createDatabaseFile(path, ["uploaded-1"])
        if schemeVersion is not None:
            _setSchemeVersion(path, schemeVersion)
        return path

    def test_a_file_of_a_newer_plugin_is_refused(self):
        path = self.uploaded(CURRENT_DATABASE_SCHEME_VERSION + 1)

        for mode in (REPLACE, APPEND):
            result = self.databaseManager.restoreFromSQLiteFile(path, mode)

            self.assertFalse(result["success"])
            self.assertIn("newer than this plugin supports", result["errorMessage"])
        self.assertEqual(_displayNames(self.localFile), ["local-1"])

    def test_a_file_that_misses_a_column_is_refused(self):
        path = self.uploaded()
        _query(path, "DROP INDEX spoolmodel_vendor")
        _query(path, "ALTER TABLE spo_spoolmodel DROP COLUMN vendor")

        for mode in (REPLACE, APPEND):
            result = self.databaseManager.restoreFromSQLiteFile(path, mode)

            self.assertFalse(result["success"])
            self.assertEqual(
                result["errorMessage"],
                "The uploaded .db file is not a SpoolManager database (columns are "
                "missing).",
            )
        self.assertEqual(_displayNames(self.localFile), ["local-1"])

    def test_a_damaged_file_is_refused(self):
        path = self.uploaded()
        _query(path, "CREATE TABLE other (a)")
        connection = sqlite3.connect(path)
        connection.executemany("INSERT INTO other VALUES (?)", [("x" * 900,)] * 50)
        connection.commit()
        connection.close()
        size = os.path.getsize(path)
        with open(path, "r+b") as damaged:
            damaged.seek(size - 4096 * 3)
            damaged.write(b"\xff" * 4096 * 3)

        result = self.databaseManager.restoreFromSQLiteFile(path, REPLACE)

        self.assertFalse(result["success"])
        self.assertEqual(
            result["errorMessage"], "The uploaded file is not a valid SQLite database."
        )
        self.assertEqual(_displayNames(self.localFile), ["local-1"])

    def test_a_failed_upgrade_brings_the_spools_back(self):
        path = self.uploaded(CURRENT_DATABASE_SCHEME_VERSION - 1)
        self.databaseManager._upgradeDatabase = mock.Mock(
            side_effect=sqlite3.OperationalError("simulated")
        )

        with self.assertLogs("test.adminDatabase", logging.ERROR):
            result = self.databaseManager.restoreFromSQLiteFile(path, REPLACE)

        self.assertFalse(result["success"])
        self.assertEqual(_displayNames(self.localFile), ["local-1"])


class TestOneImportAtATime(_TwoDatabasesTestCase):
    def test_a_second_import_is_refused(self):
        message = "Another import is still running."
        path = os.path.join(self.baseFolder, "uploaded.db")
        _createDatabaseFile(path, ["uploaded-1"])

        with self.databaseManager.exclusiveImport():
            result = self.databaseManager.restoreFromSQLiteFile(path, REPLACE)
            statuses = self._importCsv(["new-1"], REPLACE, False)

        self.assertEqual(result["errorMessage"], message)
        self.assertEqual(statuses[-1][2], [message])
        self.assertEqual(_displayNames(self.localFile), ["local-1"])
        # The next one runs.
        self._importCsv(["new-1"], REPLACE, False)
        self.assertEqual(_displayNames(self.localFile), ["new-1"])


class TestSecondDump(_TwoDatabasesTestCase):
    externalIsActive = True

    def test_a_dump_waits_for_no_other_import(self):
        with self.databaseManager.exclusiveImport():
            result = self.databaseManager.importMySQLDatabaseDump(
                dump_of(spool_row(7, "a")), "replace"
            )

        self.assertEqual(result["errorMessage"], "Another import is still running.")
        self.assertEqual(_displayNames(self.externalFile), ["external-1"])


class TestUploadedFile(_RoutesTestCase):
    def test_only_a_file_octoprint_has_stored_is_read(self):
        with mock.patch("tempfile.gettempdir", return_value=self.baseFolder):
            inside = self.upload("x")
            for path, expected in (
                (inside, os.path.realpath(inside)),
                ("/etc/hostname", None),
                (os.path.join(self.baseFolder, "..", "secret"), None),
                ("", None),
            ):
                with (
                    self.subTest(path=path),
                    _app.test_request_context(
                        "/", method="POST", data={"file.path": path}
                    ),
                ):
                    self.assertEqual(self.plugin._uploadedFile(), expected)


class TestPostgres(_RoutesTestCase):
    externalIsActive = True

    def test_no_csv_import_without_a_backup(self):
        self.databaseManager.getDatabaseSettings().type = "postgres"
        self.databaseManager._databaseSettings.type = "postgres"

        response = self.call(
            "importSpoolData",
            **{"file.path": self.upload("x"), "importCSVMode": REPLACE},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("MySQL", response.get_data(as_text=True))


def test_the_import_routes_take_more_than_the_100_kb_of_octoprint():
    plugin = plugin_module.SpoolmanagerPlugin()

    limits = {route: size for method, route, size in plugin.bodysize_hook([])}

    assert set(limits) == {"/importCSV", "/importDatabaseDump", "/importDatabaseFile"}
    assert set(limits.values()) == {100 * 1024 * 1024}


def test_the_hook_for_the_upload_size_is_registered():
    with mock.patch.object(plugin_module, "SpoolmanagerPlugin"):
        plugin_module.__plugin_load__()

    assert "octoprint.server.http.bodysize" in plugin_module.__plugin_hooks__


def test_the_template_gets_the_columns():
    plugin = plugin_module.SpoolmanagerPlugin()
    plugin._plugin_version = "1"

    columns = plugin.get_template_vars()["csvColumns"]

    assert columns[0] == {"label": "Spool Name", "mandatory": True, "description": ""}
    assert "Material Characteristic" in [column["label"] for column in columns]
