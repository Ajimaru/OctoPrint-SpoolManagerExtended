"""OctoPrint-SpoolManagerExtended: manage filament spools and track their use.

Keeps spools in a database, books the filament each print uses, warns before a
print without enough filament and reads or writes spool RFID/NFC tags.
"""

import copy
import ftplib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from urllib.parse import quote
from urllib.request import pathname2url

import flask
import octoprint.filemanager
import octoprint.plugin
from octoprint.access.permissions import Permissions
from octoprint.events import Events
from octoprint.filemanager.destinations import FileDestinations
from octoprint.util.version import (
    get_octoprint_version_string,
    is_octoprint_compatible,
)

from octoprint_SpoolManagerExtended.api import Transformer
from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI
from octoprint_SpoolManagerExtended.common import (
    CSVExportImporter,
    ErrorMessages,
    FilamentTagConstants,
    StringUtils,
)
from octoprint_SpoolManagerExtended.common.EventBusKeys import EventBusKeys
from octoprint_SpoolManagerExtended.common.FilamentDatabaseService import (
    FilamentDatabaseService,
)
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.common.StringUtils import N_
from octoprint_SpoolManagerExtended.common.TigerTagIdService import TigerTagIdService
from octoprint_SpoolManagerExtended.DatabaseManager import (
    DATABASE_FILE_NAME,
    DatabaseManager,
)
from octoprint_SpoolManagerExtended.InterruptedPrint import InterruptedPrint
from octoprint_SpoolManagerExtended.MqttManager import MqttManager
from octoprint_SpoolManagerExtended.newodometer import NewFilamentOdometer
from octoprint_SpoolManagerExtended.PendingUsage import PendingUsage
from octoprint_SpoolManagerExtended.PrinterUploadAnalysis import PrinterUploadAnalysis
from octoprint_SpoolManagerExtended.ToolRuns import ToolRuns, splitByShares
from octoprint_SpoolManagerExtended.U1RfidManager import U1RfidManager

# sentinel distinguishing "never announced" from "known to be empty (None)" in
# _lastAnnouncedSpoolIds, so the very first deselect of a tool is not swallowed
_SPOOL_SELECTION_NOT_YET_ANNOUNCED = object()

# Identifier this plugin used before it was renamed to "SpoolManagerExtended". Both the
# data folder (~/.octoprint/data/<identifier>/) and the settings namespace
# (plugins.<identifier>) are derived from it, so an existing install is only reachable
# under the old name - see _performLegacyMigration().
LEGACY_IDENTIFIER = "SpoolManager"

# Records what a migration overwrote, so it can be taken back. One file per migration
# kind, so the database and the settings can be undone independently - they are separate
# actions in separate tabs, and undoing one must not silently drop the other's record.
# Their presence is what enables the respective "Undo" button.
LEGACY_UNDO_FILE_NAMES = {
    "database": "legacy-migration-undo-database.json",
    "settings": "legacy-migration-undo-settings.json",
}

# Settings that must not be offered in the comparison dialog: the selected spool ids point
# at database rows and only make sense together with the database itself, and the version
# describes the installed plugin rather than a user choice.
LEGACY_SETTINGS_NOT_MIGRATABLE = frozenset(
    ["selectedSpoolsDatabaseIds", "installed_version"]
)


def _storageCapabilitiesOf(connection):
    # What a printer connection's own storage can do. Not to be read off the presence of
    # upload_printer_file()/download_printer_file(): OctoPrint's PrinterFilesMixin gives
    # every connector both, the download returning None where nothing can be downloaded.
    if connection is None:
        return None
    currentCapabilities = getattr(connection, "current_storage_capabilities", None)
    if callable(currentCapabilities):
        try:
            return currentCapabilities()
        except Exception:
            # a connection still coming up - the declared ones say the same about reading
            pass
    return getattr(connection, "storage_capabilities", None)


def _printerFilesByPath(connection):
    # The files on a connection's printer storage by their path; empty without a listing.
    try:
        printerFiles = connection.get_printer_files()
    except Exception:
        return {}
    filesByPath = {}
    for printerFile in printerFiles or []:
        for entry in (printerFile, *(getattr(printerFile, "children", None) or [])):
            filePath = getattr(entry, "path", None)
            if filePath:
                filesByPath[filePath] = entry
    return filesByPath


def _isGoneFromPrinter(printerFiles, path):
    # A connector may leave folders out of its listing, so a file missing in one proves
    # nothing. An absolute path is internal to the printer, not a file on its storage.
    if not printerFiles or path in printerFiles:
        return False
    return "/" not in path or path.startswith("/")


def _possibleJobPaths(reportedPath):
    # A connector may append ".3mf" to the name of a plain gcode job.
    paths = [reportedPath]
    if reportedPath.endswith(".3mf"):
        paths.append(reportedPath[: -len(".3mf")])
    return paths


def _isSameJobPath(reportedPath, path):
    # A connector may name a job without the folder of its file.
    if reportedPath == path:
        return True
    if not reportedPath or not path:
        return False
    return any(
        path == name or path.endswith("/" + name)
        for name in _possibleJobPaths(reportedPath)
    )


def _hasSameFileName(path, knownPath):
    # Whatever the folder: a connector may leave it out, or have one of its own for the
    # files from OctoPrint.
    return bool(path) and _isSameJobPath(path.rsplit("/", 1)[-1], knownPath)


def _newestFileNamed(printerFiles, path):
    # The newest other file of that name on the printer, in whatever folder, or None. The
    # name of a file internal to the printer says nothing.
    if path.startswith("/"):
        return None
    name = path.rsplit("/", 1)[-1]
    matches = [
        filePath
        for filePath in printerFiles
        if filePath != path and _isSameJobPath(name, filePath)
    ]

    def uploadedAt(filePath):
        date = getattr(printerFiles[filePath], "date", None)
        return date is not None, date

    return max(matches, key=uploadedAt, default=None)


def _isRefusedByPrinter(error):
    # The printer has no such file. Any other failed transfer may work the next time.
    while error is not None:
        if isinstance(error, ftplib.error_perm) and str(error).startswith("550"):
            return True
        error = error.__cause__
    return False


def _isConnectionLost(payload):
    # The reason of a PRINT_FAILED that OctoPrint sends when the printer's state changes
    # to an error or to closed during a print. After a cancel it is "cancelled".
    return bool(payload) and payload.get("reason") == "error"


def _mayBeReportedAgain(payload):
    # Whether a connection was lost to a printer whose print OctoPrint picks up again if
    # it goes on. It does not notice that a serial printer goes on with a print from its
    # SD card.
    return _isConnectionLost(payload) and payload.get("connector") != "serial"


class SpoolmanagerPlugin(
    SpoolManagerAPI,
    octoprint.plugin.SimpleApiPlugin,
    octoprint.plugin.SettingsPlugin,
    octoprint.plugin.AssetPlugin,
    octoprint.plugin.TemplatePlugin,
    octoprint.plugin.StartupPlugin,
    octoprint.plugin.ShutdownPlugin,
    octoprint.plugin.EventHandlerPlugin,
    octoprint.plugin.ProgressPlugin,
):
    """OctoPrint plugin that manages filament spools."""

    def initialize(self):
        """Set up the database, odometer, tag services and managers after injection."""
        self._logger.info("Start initializing")

        # cache for filament usage parsed from printer-storage files (3mf container or
        # plain gcode): (path, plate) -> (fingerprint, filament)
        self._printerFileFilamentCache = {}
        # one lock per entry of that cache. api_getJobFilamentUsage() is also called from
        # other plugins' threads - PrintJobHistoryExtended asks while this plugin's own
        # PRINT_STARTED handling reads the same file - and the bambu connector opens a
        # separate FTPS session for every download
        self._printerFileLocks = {}
        self._printerFileLocksGuard = threading.Lock()
        # set while the selected job is an unsliced project file: (path, slicedSibling)
        self._unslicedJobFile = None
        # set while the selected job's file is not on the printer any more: its path
        self._missingJobFile = None
        # where the job's file lies on the printer, as far as known, and whether that job
        # has printed since its start - see _noteStartedFile()
        self._jobFilePath = None
        self._jobHasPrinted = False
        # the last state of the printer, and whether it was idle when the job started -
        # see _endedBeforePrinting()
        self._printerState = None
        self._startedOnIdlePrinter = False
        # the print the odometer counts for: None, "sent" once its first line was sent, or
        # "reported" from its PRINT_STARTED until its end is booked - see
        # _countFromFirstLine()
        self._countedPrint = None
        # whether OctoPrint sends the print's file line by line, so that the odometer
        # counts all of it
        self._isStreamedPrint = False
        # the last note about the job's file, so that repeated lookups log it once
        self._lastPrinterFileNote = None
        # the last job file whose sliced lengths could be read, and those lengths per tool
        # - for a print whose connection is lost, see _slicedLengthsPerTool()
        self._lastSlicedLengths = (None, [])
        # cache for per-tool filament usage read from Moonraker: (host, port, path) ->
        # (filament,)
        self._moonrakerFilamentCache = {}
        # guards against booking the sliced usage twice (connectors may fire PRINT_DONE
        # multiple times)
        self._slicedUsageAlreadyBooked = False
        # own wall clock per print job - connectors may report time=0.0 in the PRINT_DONE
        # payload
        self._printJobStartedTimestamp = None
        # since when the filament that is booked next has been counted, None if unknown -
        # the first use of a spool that has none yet
        self._usageCountedSince = None
        # from PRINT_STARTED to the job's end event, and whether the printer did anything
        # else than print since then - see _isRunningPrintJobStartedAgain()
        self._printJobRunning = False
        self._printerWasIdle = False
        # the printer's pause as its state tells it, with the progress at that moment -
        # see _notePrinterState()
        self._printerPaused = False
        self._pausedProgress = None
        # snapshot of the last booked print job's usage, taken before the odometer reset
        # so external consumers (e.g. PrintJobHistoryExtended) can read it race-free; see
        # api_getLastPrintJobUsage()
        self._lastPrintJobUsage = None
        # the job's file as of its start - a connector may have cleared the current job by
        # the time the job's end is booked; see _printJobFileLocation()
        self._printJobStartFileLocation = (None, None)
        # how much of Klipper's own filament count for this job is booked already, so an
        # end event that arrives twice books the count once; see _moonrakerUsagePerTool()
        self._moonrakerUsageBooked = 0.0
        # which tool this job's file extrudes with, in the order of the file: {"runs":
        # ToolRuns} once it is read, a new dict per job; see _startReadingToolRuns()
        self._jobToolRuns = {}
        # where the printer was in its SD file when this job ended, and that file's size
        # on the card - for a job the printer prints by itself; see
        # _sdPositionUsagePerTool()
        self._printJobEndFilePosition = (None, None)
        self._sdPositionUsageBooked = False
        # how far the job got (0.0-1.0) when it ended, as the printer reported it - for a
        # job no other source can count; see _progressUsagePerTool()
        self._printJobEndProgress = None
        self._progressUsageBooked = False
        # the printer's last SD status report (M27: "SD printing byte 123/4567") as
        # (position, size) - the only record of the position left when the printer dies
        # mid-print; see on_receivedGCodeHook()
        self._lastSdStatusReport = (None, None)
        # set once this job's end has been reported with print_job_usage_booked, so a
        # repeated end event that books nothing does not replace that report with an empty
        # one
        self._printJobUsageReported = False
        # every booking of the current job, per tool, in order. A pause or a mid-print
        # spool change books and resets the odometer, so the job's end alone only sees
        # what came after the last of them; see _recordJobUsage()
        self._printJobUsagePerTool = {}

        # DATABASE
        sqlLoggingEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_SQL_LOGGING_ENABLED]
        )
        self._databaseManager = DatabaseManager(self._logger, sqlLoggingEnabled)

        databaseSettings = self._buildDatabaseSettingsFromPluginSettings()

        # init database
        self._databaseManager.initDatabase(databaseSettings, self._sendMessageToClient)
        # the filament of prints that could not be booked on their spools yet
        self._pendingUsage = PendingUsage(
            self._logger,
            self.get_plugin_data_folder(),
            self._databaseManager,
            self._bookPendingUsage,
        )
        # whether the printer's progress is still that of the print before
        self._isProgressOutdated = False
        # what is booked of a print whose connection was lost
        self._interruptedPrint = InterruptedPrint(
            self._logger, self.get_plugin_data_folder()
        )

        self.myFilamentOdometer = NewFilamentOdometer(self._extrusionValuesChanged)
        # sliced usage of files uploaded to a printer's storage that cannot be read back
        # later, see on_filePreprocessor()
        self._printerUploadAnalysis = PrinterUploadAnalysis(
            self._logger,
            self.get_plugin_data_folder(),
        )
        self._applyG90Setting()

        self._filamentManagerPluginImplementation = None
        self._filamentManagerPluginImplementationState = None

        self._lastPrintState = None

        # last databaseId (or None) announced via spool_selected/spool_deselected per
        # toolIndex, so _announceSpoolSelectionChange() only fires on real transitions
        self._lastAnnouncedSpoolIds = {}

        self.metaDataFilamentLengths = []

        self.alreadyCanceled = False

        # MQTT (read-only publishing). Subscribed here: OctoPrint-MQTT connects later and
        # subscribes then; the first publish waits until the broker is there.
        self._mqttManager = MqttManager(self, self._logger)
        self._mqttManager.initialize()
        # Snapmaker U1 RFID self-reporter (read-only spool selection). The detection
        # chain runs later in on_after_startup, when the printer connection is up.
        self._u1RfidManager = U1RfidManager(self, self._logger)
        self._filamentDatabaseService = FilamentDatabaseService(
            self.get_plugin_data_folder(), self._logger, self._plugin_version
        )
        self._tigerTagIdService = TigerTagIdService(
            self.get_plugin_data_folder(),
            self._logger,
            self._plugin_version,
            is_enabled=lambda: self._settings.get_boolean(
                [SettingsKeys.SETTINGS_KEY_TIGERTAG_IDS_AUTO_UPDATE_ENABLED]
            ),
        )
        FilamentTagConstants.setTigerTagIdService(self._tigerTagIdService)

        self._logger.info("Done initializing")
        pass

    def _getLegacyDataFolder(self):
        """
        Path of the data folder left behind under the plugin's previous identifier
        "SpoolManager" (before the rename to "SpoolManagerExtended"), or None if
        there is none. Pure lookup, no side effects.
        """
        legacyDataFolder = os.path.join(
            self._settings.getBaseFolder("data"), LEGACY_IDENTIFIER
        )
        if not os.path.isdir(legacyDataFolder):
            return None
        return legacyDataFolder

    def _isLegacyMigrationAvailable(self):
        """
        Whether there is anything worth migrating from a previous SpoolManager install.

        Deliberately ignores a legacy folder that only holds the SpoolmanDB/TigerTag
        caches: the old plugin recreates those on its own, so treating them as
        "migratable" would show the migration hint forever with nothing to adopt.
        """
        legacyDataFolder = self._getLegacyDataFolder()
        if legacyDataFolder is not None:
            if os.path.isfile(os.path.join(legacyDataFolder, DATABASE_FILE_NAME)):
                return True

        legacySettings = self._settings.global_get(["plugins", LEGACY_IDENTIFIER])
        if legacySettings:
            return True

        return False

    def _databaseHoldsSpools(self, databaseFile):
        """
        Whether the SQLite file at databaseFile contains at least one spool.

        Read directly via sqlite3 rather than through the DatabaseManager: the plugin
        keeps its own database open, and this has to inspect a file that may not be the
        one currently connected. Anything unreadable counts as "no spools" - an
        unusable file is not worth guarding against being replaced.
        """
        if not os.path.isfile(databaseFile):
            return False
        try:
            connection = sqlite3.connect(databaseFile)
            try:
                cursor = connection.execute("SELECT COUNT(*) FROM spo_spoolmodel")
                return cursor.fetchone()[0] > 0
            finally:
                connection.close()
        except Exception:
            self._logger.exception(
                "Could not read '%s', treating it as empty" % databaseFile
            )
            return False

    def _readLegacyDatabasePreview(self, databaseFile, spoolLimit=10):
        """
        Summary of what a legacy database holds, for the confirmation dialog: counts,
        scheme version, total remaining weight and the first few spools by name.

        Opened read-only (sqlite3 URI mode=ro): the file still belongs to the old plugin,
        which may well be running, and a preview must not create a journal next to it or
        touch the file in any way.
        """
        preview = {
            "readable": False,
            "spoolCount": 0,
            "templateCount": 0,
            "schemeVersion": None,
            "totalRemainingWeight": 0.0,
            "spools": [],
            "moreSpools": 0,
        }
        if not os.path.isfile(databaseFile):
            return preview

        try:
            uri = "file:%s?mode=ro" % pathname2url(databaseFile)
            connection = sqlite3.connect(uri, uri=True)
            try:
                # regular spools store NULL in isTemplate, not False - see
                # loadSpoolByCode()
                preview["spoolCount"] = connection.execute(
                    "SELECT COUNT(*) FROM spo_spoolmodel WHERE isTemplate IS NULL OR "
                    "isTemplate = 0"
                ).fetchone()[0]
                preview["templateCount"] = connection.execute(
                    "SELECT COUNT(*) FROM spo_spoolmodel WHERE isTemplate = 1"
                ).fetchone()[0]
                preview["totalRemainingWeight"] = (
                    connection.execute(
                        "SELECT COALESCE(SUM(remainingWeight), 0) FROM spo_spoolmodel "
                        "WHERE isTemplate IS NULL OR isTemplate = 0"
                    ).fetchone()[0]
                    or 0.0
                )
                for row in connection.execute(
                    "SELECT displayName, material, remainingWeight FROM spo_spoolmodel "
                    "WHERE isTemplate IS NULL OR isTemplate = 0 "
                    "ORDER BY databaseId LIMIT ?",
                    (spoolLimit,),
                ):
                    preview["spools"].append(
                        {
                            "displayName": row[0],
                            "material": row[1],
                            "remainingWeight": row[2],
                        }
                    )
                preview["moreSpools"] = max(
                    0, preview["spoolCount"] - len(preview["spools"])
                )
                try:
                    schemeRow = connection.execute(
                        "SELECT value FROM spo_pluginmetadatamodel "
                        "WHERE key = 'databaseSchemeVersion'"
                    ).fetchone()
                    if schemeRow is not None:
                        preview["schemeVersion"] = schemeRow[0]
                except Exception:
                    # a database without the metadata table is still worth previewing
                    pass
                preview["readable"] = True
            finally:
                connection.close()
        except Exception:
            # Not an error worth failing on: an unreadable file simply cannot be
            # summarised, and the dialog says so while still offering the copy.
            self._logger.exception("Could not read legacy database '%s'" % databaseFile)

        return preview

    def _classifyLegacyFile(self, entryName):
        """
        What kind of file an entry in the legacy data folder is, which decides whether the
        dialog preselects it: the database is the point of the exercise, caches rebuild
        themselves (the SpoolmanDB index alone is ~10 MB), backups are the user's call.
        """
        if entryName == DATABASE_FILE_NAME:
            return "database"
        if entryName.endswith("_index.json") or entryName.endswith("_installation_id"):
            return "cache"
        if (
            entryName.startswith("spoolmanager-backup")
            or entryName.startswith("spoolmanager_external_backup")
            or entryName.startswith("SpoolManager-backup")
            or entryName.endswith(".sql")
            or entryName.endswith(".csv")
        ):
            return "backup"
        return "other"

    def _getLegacyFileEntries(self):
        """Entries of the legacy data folder, annotated for the migration dialog."""
        legacyDataFolder = self._getLegacyDataFolder()
        if legacyDataFolder is None:
            return []

        entries = []
        for entryName in sorted(os.listdir(legacyDataFolder)):
            path = os.path.join(legacyDataFolder, entryName)
            kind = self._classifyLegacyFile(entryName)
            try:
                size = (
                    sum(
                        os.path.getsize(os.path.join(root, name))
                        for root, _dirs, files in os.walk(path)
                        for name in files
                    )
                    if os.path.isdir(path)
                    else os.path.getsize(path)
                )
            except OSError:
                size = 0
            entries.append(
                {
                    "name": entryName,
                    "kind": kind,
                    "size": size,
                    "isDirectory": os.path.isdir(path),
                    # only the database is worth taking by default
                    "preselected": kind == "database",
                }
            )
        return entries

    def _getUndoFilePath(self, undoKind):
        return os.path.join(
            self.get_plugin_data_folder(), LEGACY_UNDO_FILE_NAMES[undoKind]
        )

    def _isLegacyMigrationUndoAvailable(self, undoKind):
        return os.path.isfile(self._getUndoFilePath(undoKind))

    def _writeUndoRecord(self, undoKind, replacedFiles, previousSettings):
        """
        Records what a migration overwrote so it can be taken back. One step per kind:
        the previous database migration and the previous settings migration can each be
        undone, but not a whole chain - more levels would just litter the data folder,
        and the legacy folder itself is the real way back.
        """
        record = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "replacedFiles": replacedFiles,
            "previousSettings": previousSettings,
        }
        try:
            with open(self._getUndoFilePath(undoKind), "w") as undoFile:
                json.dump(record, undoFile, indent=2)
        except Exception:
            # Losing the undo record must not fail the migration itself - the data is
            # already copied at this point, and the legacy folder is still intact.
            self._logger.exception("Could not write the migration undo record")

    def _isLegacyMigrationDone(self):
        """
        Whether a migration has already run. Used to retire the banner: the legacy folder
        is deliberately kept (we copy, never move), so its mere presence would keep the
        hint up forever - even for someone who migrated everything on day one.

        An undo brings the banner back, which is the point: at that moment there really
        is something left to migrate again.
        """
        return any(
            self._isLegacyMigrationUndoAvailable(undoKind)
            for undoKind in LEGACY_UNDO_FILE_NAMES
        )

    def _hasLegacySettings(self):
        """
        Whether the old install has a settings namespace at all - the settings migration
        button is pointless without one, even when a legacy database is present.
        """
        return bool(self._settings.global_get(["plugins", LEGACY_IDENTIFIER]))

    def _performLegacyMigration(
        self, overwriteExisting=False, includeSettings=True, fileNames=None
    ):
        """
        Copies data and (optionally) settings of a previous SpoolManager install into this
        plugin's own data folder / settings namespace. Triggered by the user from the
        settings, never automatically - it touches user data.

        The legacy folder is left untouched (copy, not move), so the old install stays
        usable as a fallback. Files that would be overwritten are kept as
        "<name>.pre-migration-<timestamp>" and recorded for undoLegacyMigration().

        fileNames=None copies every entry; a list restricts it to those names.

        Returns a result dict mirroring the shape used by upgradeDatabaseScheme():
        {"success": bool, "errorMessage": str, "conflict": bool, "copiedFiles": int,
         "settingsMigrated": bool, "schemeUpgradeNeeded": bool}
        """

        def failure(errorMessage, conflict=False):
            return {
                "success": False,
                "errorMessage": errorMessage,
                "conflict": conflict,
                "copiedFiles": 0,
                "settingsMigrated": False,
            }

        legacyDataFolder = self._getLegacyDataFolder()
        legacySettings = self._settings.global_get(["plugins", LEGACY_IDENTIFIER])

        if legacyDataFolder is None and not legacySettings:
            return failure(
                "No previous SpoolManager installation found. Nothing to migrate."
            )

        newDataFolder = self.get_plugin_data_folder()
        legacyDatabaseFile = (
            os.path.join(legacyDataFolder, DATABASE_FILE_NAME)
            if legacyDataFolder is not None
            else None
        )
        hasLegacyDatabase = legacyDatabaseFile is not None and os.path.isfile(
            legacyDatabaseFile
        )
        # a database only moves when it is actually part of the selection
        databaseIsSelected = hasLegacyDatabase and (
            fileNames is None or DATABASE_FILE_NAME in fileNames
        )

        # Only a database holding actual spools is worth protecting. The plugin creates an
        # empty one on first start, so testing for the file alone would confront every
        # existing user with a data-loss warning that does not apply to them.
        targetDatabaseFile = os.path.join(newDataFolder, DATABASE_FILE_NAME)
        if (
            databaseIsSelected
            and self._databaseHoldsSpools(targetDatabaseFile)
            and not overwriteExisting
        ):
            return failure(
                "This installation already has its own database with spools in it. "
                "Migrating would replace it with the one from the previous "
                "SpoolManager install.",
                conflict=True,
            )

        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        replacedFiles = []
        copiedFiles = 0
        try:
            if legacyDataFolder is not None:
                os.makedirs(newDataFolder, exist_ok=True)
                for entryName in os.listdir(legacyDataFolder):
                    if fileNames is not None and entryName not in fileNames:
                        continue
                    sourcePath = os.path.join(legacyDataFolder, entryName)
                    targetPath = os.path.join(newDataFolder, entryName)
                    # keep whatever is about to be replaced, so the undo has something
                    # to put back
                    if os.path.exists(targetPath) and not os.path.isdir(targetPath):
                        backupName = "%s.pre-migration-%s" % (entryName, timestamp)
                        os.rename(targetPath, os.path.join(newDataFolder, backupName))
                        replacedFiles.append(
                            {"name": entryName, "backupName": backupName}
                        )
                    if os.path.isdir(sourcePath):
                        shutil.copytree(sourcePath, targetPath, dirs_exist_ok=True)
                    else:
                        shutil.copy2(sourcePath, targetPath)
                    copiedFiles += 1
                self._logger.info(
                    "Migrated %s entries from '%s' to '%s' (originals kept)"
                    % (copiedFiles, legacyDataFolder, newDataFolder)
                )
        except Exception:
            # str(e) of an OSError names both absolute data folder paths
            self._logger.exception("Legacy data migration failed")
            return failure(ErrorMessages.userFacingError("copy the data folder"))

        settingsMigrated = False
        previousSettings = {}
        try:
            if includeSettings and legacySettings:
                previousSettings = self._captureSettingsForUndo(legacySettings.keys())
                for key, value in legacySettings.items():
                    self._settings.set([key], value)
                self._settings.save()
                settingsMigrated = True
                self._logger.info(
                    "Migrated settings from 'plugins.%s' to 'plugins.%s'"
                    % (LEGACY_IDENTIFIER, self._identifier)
                )
        except Exception:
            self._logger.exception("Legacy settings migration failed")
            return failure(
                ErrorMessages.userFacingError(
                    "migrate the settings", "The data was copied."
                )
            )

        # Written whenever something was actually migrated, not only when files were
        # replaced: migrating into an empty install overwrites nothing, but it still has
        # to count as done - otherwise the banner would never retire for exactly the
        # users the migration is meant for.
        if copiedFiles or replacedFiles or previousSettings:
            self._writeUndoRecord("database", replacedFiles, previousSettings)

        # The migrated database predates this plugin's scheme version, so an upgrade is
        # the expected next step - reported so the UI can say so instead of looking
        # broken.
        schemeUpgradeNeeded = False
        try:
            if databaseIsSelected:
                schemeUpgradeNeeded = self._databaseManager.isSchemeUpgradeNeeded()
        except Exception:
            self._logger.exception(
                "Could not determine whether a scheme upgrade is needed after migration"
            )

        return {
            "success": True,
            "errorMessage": None,
            "conflict": False,
            "copiedFiles": copiedFiles,
            "settingsMigrated": settingsMigrated,
            "schemeUpgradeNeeded": schemeUpgradeNeeded,
        }

    def _captureSettingsForUndo(self, keys):
        """
        Current value of each key before it is overwritten. A key that has no value of its
        own yet is recorded as None, so the undo removes it again rather than writing a
        value the user never had.
        """
        captured = {}
        for key in keys:
            try:
                captured[key] = self._settings.get([key])
            except Exception:
                captured[key] = None
        return captured

    def _getLegacySettingsKeys(self):
        """
        Every setting the old plugin knows, not just the ones it has stored.

        OctoPrint only writes settings that differ from their default, so a plugin the
        user barely touched stores a handful of keys while knowing dozens - listing only
        the stored ones would hide most of the comparison (currencySymbol and friends
        simply would not appear).

        Read from the old plugin's own SettingsKeys when it is installed; otherwise fall
        back to ours, which is a superset - the old plugin has no key we lack.
        """
        try:
            from octoprint_SpoolManager.common.SettingsKeys import (
                SettingsKeys as LegacySettingsKeys,
            )

            source = LegacySettingsKeys
        except Exception:
            source = SettingsKeys

        return {
            getattr(source, name)
            for name in dir(source)
            if name.startswith("SETTINGS_KEY_") and isinstance(getattr(source, name), str)
        }

    def _getLegacySettingsComparison(self):
        """
        Rows for the settings comparison dialog: what the old install has, what this one
        has, and what would apply where nothing is stored.
        """
        legacySettings = self._settings.global_get(["plugins", LEGACY_IDENTIFIER]) or {}
        defaults = self.get_settings_defaults()

        # stored values first, then everything else the old plugin knows - a value it
        # never stored still applies over there, and may well differ from ours
        candidateKeys = set(legacySettings.keys()) | self._getLegacySettingsKeys()

        rows = []
        for key in sorted(candidateKeys):
            if key in LEGACY_SETTINGS_NOT_MIGRATABLE:
                continue

            legacyIsStored = key in legacySettings
            # the shared defaults are identical between both plugins, so ours stand in
            # for what the old install actually applies
            legacyValue = legacySettings.get(key) if legacyIsStored else defaults.get(key)

            try:
                currentValue = self._settings.get([key])
            except Exception:
                currentValue = None
            defaultValue = defaults.get(key)
            effectiveValue = currentValue if currentValue is not None else defaultValue

            # a key neither side knows a value for carries no information
            if legacyValue is None and effectiveValue is None:
                continue

            rows.append(
                {
                    "key": key,
                    "legacyValueText": self._formatSettingValue(legacyValue),
                    "legacyIsDefault": not legacyIsStored,
                    "currentValueText": self._formatSettingValue(effectiveValue),
                    "currentIsDefault": currentValue is None,
                    "differs": legacyValue != effectiveValue,
                }
            )
        return rows

    @staticmethod
    def _formatSettingValue(value):
        """Settings as display text, so the dialog does not have to format anything."""
        if value is None:
            return ""
        if isinstance(value, bool):
            return "yes" if value else "no"
        if isinstance(value, (list, dict)):
            try:
                return json.dumps(value, separators=(", ", ": "))
            except Exception:
                return str(value)
        return str(value)

    def _applyLegacySettings(self, keys):
        """Writes only the named keys from the legacy namespace into this plugin's own."""
        legacySettings = self._settings.global_get(["plugins", LEGACY_IDENTIFIER]) or {}
        defaults = self.get_settings_defaults()
        knownKeys = self._getLegacySettingsKeys()

        # A key the old plugin knows but never stored still has a value over there - its
        # default - and the dialog offers it, so applying it has to work too.
        selectedValues = {}
        for key in keys:
            if key in LEGACY_SETTINGS_NOT_MIGRATABLE:
                continue
            if key in legacySettings:
                selectedValues[key] = legacySettings[key]
            elif key in knownKeys and key in defaults:
                selectedValues[key] = defaults[key]

        selected = sorted(selectedValues.keys())
        if not selected:
            return {
                "success": False,
                "errorMessage": "No settings were selected.",
                "appliedCount": 0,
            }

        try:
            previousSettings = self._captureSettingsForUndo(selected)
            for key in selected:
                self._settings.set([key], selectedValues[key])
            self._settings.save()
            self._writeUndoRecord("settings", [], previousSettings)
            self._applyDatabaseSettings()
        except Exception:
            self._logger.exception("Applying legacy settings failed")
            return {
                "success": False,
                "errorMessage": ErrorMessages.userFacingError("apply the settings"),
                "appliedCount": 0,
            }

        self._logger.info(
            "Applied %s setting(s) from 'plugins.%s'" % (len(selected), LEGACY_IDENTIFIER)
        )
        return {"success": True, "errorMessage": None, "appliedCount": len(selected)}

    def _undoLegacyMigration(self, undoKind):
        """
        Puts back what the named migration replaced: the saved files and the settings
        values it overwrote. Keys that had no value before are removed again.

        The two kinds are independent - undoing the settings migration leaves a database
        migration untouched, and the other way round.
        """
        undoFilePath = self._getUndoFilePath(undoKind)
        if not os.path.isfile(undoFilePath):
            return {
                "success": False,
                "errorMessage": "There is nothing to undo.",
                "restoredFiles": 0,
                "restoredSettings": 0,
            }

        try:
            with open(undoFilePath) as undoFile:
                record = json.load(undoFile)
        except Exception:
            # JSONDecodeError text, or an OSError naming the plugin data folder
            self._logger.exception("Could not read the migration undo record")
            return {
                "success": False,
                "errorMessage": ErrorMessages.userFacingError("read the undo record"),
                "restoredFiles": 0,
                "restoredSettings": 0,
            }

        dataFolder = self.get_plugin_data_folder()
        restoredFiles = 0
        try:
            for entry in record.get("replacedFiles", []):
                backupPath = os.path.join(dataFolder, entry["backupName"])
                targetPath = os.path.join(dataFolder, entry["name"])
                if not os.path.isfile(backupPath):
                    continue
                if os.path.exists(targetPath):
                    os.remove(targetPath)
                os.rename(backupPath, targetPath)
                restoredFiles += 1
        except Exception:
            self._logger.exception("Restoring the replaced files failed")
            return {
                "success": False,
                "errorMessage": ErrorMessages.userFacingError("restore the files"),
                "restoredFiles": restoredFiles,
                "restoredSettings": 0,
            }

        restoredSettings = 0
        try:
            previousSettings = record.get("previousSettings", {})
            for key, value in previousSettings.items():
                # None means "had no value of its own" - set(None) makes OctoPrint drop
                # the key again, which is exactly the state we are restoring
                self._settings.set([key], value)
                restoredSettings += 1
            if previousSettings:
                self._settings.save()
                self._applyDatabaseSettings()
        except Exception:
            self._logger.exception("Restoring the previous settings failed")
            return {
                "success": False,
                "errorMessage": ErrorMessages.userFacingError(
                    "restore the settings", "The files were restored."
                ),
                "restoredFiles": restoredFiles,
                "restoredSettings": restoredSettings,
            }

        try:
            os.remove(undoFilePath)
        except OSError:
            self._logger.exception("Could not remove the migration undo record")

        self._logger.info(
            "Undid the last migration: %s file(s), %s setting(s) restored"
            % (restoredFiles, restoredSettings)
        )
        return {
            "success": True,
            "errorMessage": None,
            "restoredFiles": restoredFiles,
            "restoredSettings": restoredSettings,
        }

    ##################################################################### public functions

    def checkRemainingFilament(self, forToolIndex=None, shouldWarn=True):
        """
        Checks if all spools or single spool includes enough filament :param forToolIndex
        check only for the provided toolIndex :return: see @param shouldWarn: can be set
        to 'False' if warnings should not be sent to the user
        """
        shouldWarn = shouldWarn and self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_WARN_IF_FILAMENT_NOT_ENOUGH]
        )

        # - check, if spool change in pause-mode

        # - check if new spool fits for current printjob
        selectedSpools = self.loadSelectedSpools()

        requiredWeightResult = self._evaluateRequiredWeight(
            selectedSpools, forToolIndex, shouldWarn
        )
        # "metaDataMissing": metaDataMissing,
        # "warnUser": fromPluginSettings,
        # "attributesMissing": someAttributesMissing,
        # "notEnough": notEnough,
        # "detailedSpoolResult": [
        #               "toolIndex": toolIndex,
        #               "requiredWeight": requiredWeight,
        #               "requiredLength": filamentLength,
        #               "remainingWeight": remainingWeight,
        #               "diameter": diameter,
        #               "density": density,
        #               "notEnough": notEnough,
        #               "spoolSelected": True
        # ]

        # for a single check, don't send the info to the browser
        if forToolIndex is None:
            requiredWeightResult["action"] = "requiredFilamentChanged"
            self._sendDataToClient(requiredWeightResult)

        return requiredWeightResult

    def update_temp_offsets(self):
        """Set the temperature offsets in OctoPrint to those of the selected spools.

        Every offset that is turned on in the settings is sent, 0 where no spool has a
        value: OctoPrint only adds to the offsets it has, so one left out would stay from
        the spool before. Bed and enclosure follow the last tool whose spool has a value.
        """
        toolOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_TOOL_OFFSET_ENABLED]
        )
        bedOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_BED_OFFSET_ENABLED]
        )
        enclosureOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_ENCLOSURE_OFFSET_ENABLED]
        )
        if not (toolOffsetEnabled or bedOffsetEnabled or enclosureOffsetEnabled):
            return

        try:
            printerProfile = self._printer_profile_manager.get_current_or_default()
            toolCount = printerProfile["extruder"]["count"]
            toolOffsets = {"tool%d" % toolIndex: 0 for toolIndex in range(toolCount)}
            bedOffset = 0
            enclosureOffset = 0
            for toolIndex, spoolModel in enumerate(self._lastKnownSelectedSpools()):
                if toolIndex >= toolCount or spoolModel is None:
                    continue
                if spoolModel.offsetTemperature is not None:
                    toolOffsets["tool%d" % toolIndex] = spoolModel.offsetTemperature
                if spoolModel.offsetBedTemperature is not None:
                    bedOffset = spoolModel.offsetBedTemperature
                if spoolModel.offsetEnclosureTemperature is not None:
                    enclosureOffset = spoolModel.offsetEnclosureTemperature

            offsets = {}
            if toolOffsetEnabled:
                offsets.update(toolOffsets)
            if bedOffsetEnabled:
                offsets["bed"] = bedOffset
            if enclosureOffsetEnabled:
                offsets["chamber"] = enclosureOffset
            self._printer.set_temperature_offset(offsets)
        except Exception:
            self._logger.exception("Temperature offsets failed to set")
            self._sendMessageToClient(
                "warning",
                "Temperature offsets failed to set!",
                ErrorMessages.userFacingError("apply the temperature offsets"),
            )

    def clear_temp_offsets(self):
        """Reset the temperature offsets a spool applied to its tool, bed and
        enclosure.
        """
        toolOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_TOOL_OFFSET_ENABLED]
        )
        bedOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_BED_OFFSET_ENABLED]
        )
        enclosureOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_ENCLOSURE_OFFSET_ENABLED]
        )

        offset_dict = dict()
        if toolOffsetEnabled:
            printer_profile = self._printer_profile_manager.get_current_or_default()
            printerProfileToolCount = printer_profile["extruder"]["count"]
            # for toolIndex, filamentLength in enumerate(self.metaDataFilamentLengths):
            for toolIndex in range(printerProfileToolCount):
                # toolIndex should be tool0
                offset_dict["tool" + str(toolIndex)] = 0

        if bedOffsetEnabled:
            offset_dict["bed"] = 0

        if enclosureOffsetEnabled:
            offset_dict["chamber"] = 0

        if len(offset_dict) != 0:
            self._printer.set_temperature_offset(offset_dict)

    #################################################################### private functions

    def _sendDataToClient(self, payloadDict):
        self._plugin_manager.send_plugin_message(self._identifier, payloadDict)

    def _sendMessageToClient(self, type, title, message, autoclose=False):
        self._logger.warning("SendToClient: " + type + "#" + title + "#" + message)
        self._sendDataToClient(
            dict(
                action="showPopUp",
                type=type,
                title=title,
                message=message,
                autoclose=autoclose,
            )
        )

    def _sendPayload2EventBus(self, eventKey, eventPayload):

        # Must match what OctoPrint derives from the identifier for
        # register_custom_events, otherwise the events fired here are not the ones
        # registered on the event bus.
        eventName = "plugin_" + self._identifier.lower() + "_" + eventKey
        self._logger.info(
            "Send Event '"
            + eventName
            + "' with payload '"
            + str(eventPayload)
            + "' to event-bus"
        )
        self._event_bus.fire(eventName, payload=eventPayload)

        mqttManager = getattr(self, "_mqttManager", None)
        if mqttManager is not None:
            mqttManager.handleEvent(eventKey, eventPayload)

    def _announceSpoolSelectionChange(self, toolIndex, spoolModel):
        """
        Fire spool_selected/spool_deselected for toolIndex only if the spool assigned
        to it actually changed since the last announcement. Prevents event spam from
        callers that re-select the same spool (e.g. repeated RFID reads).
        """
        newDatabaseId = spoolModel.databaseId if spoolModel is not None else None
        lastDatabaseId = self._lastAnnouncedSpoolIds.get(
            toolIndex, _SPOOL_SELECTION_NOT_YET_ANNOUNCED
        )
        if lastDatabaseId == newDatabaseId:
            return

        self._lastAnnouncedSpoolIds[toolIndex] = newDatabaseId

        if spoolModel is not None:
            eventPayload = {
                "toolId": toolIndex,
                "databaseId": spoolModel.databaseId,
                "spoolName": spoolModel.displayName,
                "material": spoolModel.material,
                "colorName": spoolModel.colorName,
                "remainingWeight": spoolModel.remainingWeight,
            }
            self._sendPayload2EventBus(
                EventBusKeys.EVENT_BUS_SPOOL_SELECTED, eventPayload
            )
        else:
            eventPayload = {"toolId": toolIndex, "databaseId": None}
            self._sendPayload2EventBus(
                EventBusKeys.EVENT_BUS_SPOOL_DESELECTED, eventPayload
            )

    def _checkForMissingPluginInfos(self, sendToClient=False):

        pluginInfo = self._getPluginInformation("filamentmanager")
        self._filamentManagerPluginImplementationState = pluginInfo[0]
        self._filamentManagerPluginImplementation = pluginInfo[1]

        self._logger.info(
            "Plugin-State: "
            "filamentmanager=" + self._filamentManagerPluginImplementationState + " "
        )
        pass

    # get the plugin with status information
    # [0] == status-string
    # [1] == implementation of the plugin
    def _getPluginInformation(self, pluginKey):

        status = None
        implementation = None

        if pluginKey in self._plugin_manager.plugins:
            plugin = self._plugin_manager.plugins[pluginKey]
            if plugin is not None:
                if plugin.enabled:
                    status = "enabled"
                    # for OP 1.4.x we need to check against "incompatible"-attribute
                    if hasattr(plugin, "incompatible"):
                        if not plugin.incompatible:
                            implementation = plugin.implementation
                        else:
                            status = "incompatible"
                    else:
                        # OP 1.3.x
                        implementation = plugin.implementation
                    pass
                else:
                    status = "disabled"
        else:
            status = "missing"

        return [status, implementation]

    def _extrusionValuesChanged(self, newExtrusionValues):
        if self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_EXTRUSION_DEBUGGING_ENABLED]
        ):
            self._sendDataToClient(
                dict(action="extrusionValuesChanged", extrusionValues=newExtrusionValues)
            )

        pass

    def _getCurrentJobFileLocation(self):
        # Classic job data dict, filled once a file is selected on serial printers
        currentData = self._printer.get_current_data()
        if "job" in currentData:
            jobData = currentData["job"]
            if "file" in jobData:
                fileData = jobData["file"]
                origin = fileData.get("origin")
                path = fileData.get("path")
                if origin is not None and path is not None:
                    return origin, path

        # OctoPrint >= 2.0 job model: connector plugins (e.g. bambu_connector) don't
        # populate the classic job dict ("Cannot load job: printer doesn't support it")
        currentJob = getattr(self._printer, "current_job", None)
        if currentJob is not None:
            origin = getattr(currentJob, "storage", None)
            path = getattr(currentJob, "path", None)
            if origin is not None and path is not None:
                return origin, path

        return None, None

    # `; filament used [mm] = 42.31` or, multi-tool, `= 0.00, 0.00, 0.00, 21872.80`
    FILAMENT_USED_MM_PATTERN = re.compile(
        r"^;\s*filament\s+used\s*\[mm\]\s*=\s*(.+)$", re.IGNORECASE | re.MULTILINE
    )
    FILAMENT_USED_CM3_PATTERN = re.compile(
        r"^;\s*filament\s+used\s*\[cm3\]\s*=\s*(.+)$", re.IGNORECASE | re.MULTILINE
    )

    def _parseFilamentLengthsFromGcodeComments(self, fileOrPath, tailBytes=65536):
        """
        Per-tool filament usage from the slicer's summary comments in a plain gcode file.

        Bambu Studio / Orca write `; filament used [mm] = ...` into the footer of every
        gcode they emit - a scalar for a single-tool job, one comma-separated value per
        tool otherwise. Files sent straight to a Bambu printer's storage arrive as plain
        gcode with no analysis metadata and no 3mf container anywhere, so these comments
        are the only record of the sliced usage.

        Returns None whenever nothing usable is found, which leaves the rest of
        _getFilamentMetaData()'s chain in charge.
        """
        # the summary block sits in the footer, so read the tail instead of the whole
        # file - printer-storage gcode runs to megabytes
        try:
            if hasattr(fileOrPath, "read"):
                try:
                    fileOrPath.seek(max(0, self._streamLength(fileOrPath) - tailBytes))
                except Exception:
                    fileOrPath.seek(0)
                rawTail = fileOrPath.read()
            else:
                with open(fileOrPath, "rb") as gcodeFile:
                    fileSize = os.fstat(gcodeFile.fileno()).st_size
                    gcodeFile.seek(max(0, fileSize - tailBytes))
                    rawTail = gcodeFile.read()
        except Exception as e:
            self._logger.debug(
                "could not read gcode '%s' for filament comments: %s" % (fileOrPath, e)
            )
            return None

        if isinstance(rawTail, bytes):
            tail = rawTail.decode("utf-8", errors="replace")
        else:
            tail = rawTail

        lengths = self._parseFilamentCommentValues(tail, self.FILAMENT_USED_MM_PATTERN)
        if lengths is None:
            return None
        volumes = self._parseFilamentCommentValues(tail, self.FILAMENT_USED_CM3_PATTERN)

        filament = {}
        for toolIndex, usedLength in enumerate(lengths):
            if usedLength <= 0:
                # tools this job never touches must stay absent, not be reported as 0 -
                # that distinction is what tells allowedToPrint() which tools are in use
                continue
            toolData = {"length": usedLength}
            if volumes is not None and toolIndex < len(volumes):
                # gcode reports cm3, the metadata format expects mm3
                toolData["volume"] = volumes[toolIndex] * 1000.0
            filament["tool%d" % toolIndex] = toolData

        return filament if filament else None

    def _streamLength(self, stream):
        currentPosition = stream.tell()
        try:
            stream.seek(0, os.SEEK_END)
            return stream.tell()
        finally:
            stream.seek(currentPosition)

    def _parseFilamentCommentValues(self, text, pattern):
        """Last match of `pattern` as a list of floats, or None if unusable."""
        matches = pattern.findall(text)
        if not matches:
            return None

        # a reprint appends a second summary block; the last one describes this job
        values = []
        for rawValue in matches[-1].split(","):
            try:
                values.append(float(rawValue.strip()))
            except (TypeError, ValueError):
                return None
        return values if values else None

    def _parseFilamentLengthsFromBambu3mf(self, fileOrPath, plate=1):
        # bambu-studio/orca .gcode.3mf containers carry the sliced filament usage in
        # Metadata/slice_info.config: <plate><filament id="1" used_m="1.03"
        # used_g="3.08"/></plate>
        try:
            with zipfile.ZipFile(fileOrPath) as zipFile:
                sliceInfoName = None
                for name in zipFile.namelist():
                    if name.lower() == "metadata/slice_info.config":
                        sliceInfoName = name
                        break
                if sliceInfoName is None:
                    return None
                root = ET.fromstring(zipFile.read(sliceInfoName))
        except Exception as e:
            self._logger.debug("could not parse 3mf '%s': %s" % (fileOrPath, e))
            return None

        try:
            plate = int(plate)
        except (TypeError, ValueError):
            plate = 1

        result = {}
        for plateNode in root.iter("plate"):
            plateIndex = None
            for metaNode in plateNode.findall("metadata"):
                if metaNode.get("key") == "index":
                    try:
                        plateIndex = int(metaNode.get("value"))
                    except (TypeError, ValueError):
                        pass
            if plateIndex is not None and plateIndex != plate:
                continue
            for filamentNode in plateNode.findall("filament"):
                try:
                    toolIndex = int(filamentNode.get("id")) - 1
                    usedMeters = float(filamentNode.get("used_m"))
                except (TypeError, ValueError):
                    continue
                result["tool%d" % toolIndex] = {"length": usedMeters * 1000.0}
            if result:
                break
        return result if result else None

    def _is3mfWithoutSliceData(self, fileOrPath):
        """
        True for a 3mf that carries no sliced result at all.

        Bambu Studio / Orca keep the project file ("X.3mf": geometry and settings) next to
        the sliced job ("X.gcode.3mf") on printer storage. Both contain a
        Metadata/slice_info.config, but the project file's holds nothing but a <header> -
        no <plate>, and so no filament figures. Picking that one is easy to do by accident
        (the names differ only by ".gcode"), and there is nothing to wait for: an unsliced
        file cannot state a filament requirement.
        """
        try:
            with zipfile.ZipFile(fileOrPath) as zipFile:
                sliceInfoName = None
                for name in zipFile.namelist():
                    if name.lower() == "metadata/slice_info.config":
                        sliceInfoName = name
                        break
                if sliceInfoName is None:
                    return False
                root = ET.fromstring(zipFile.read(sliceInfoName))
        except Exception:
            return False

        return next(root.iter("plate"), None) is None

    def _findSlicedCompanionFile(self, connection, path):
        """Name of the sliced sibling of an unsliced project file, if one is on
        storage."""
        if not path.lower().endswith(".3mf") or path.lower().endswith(".gcode.3mf"):
            return None
        candidate = path[: -len(".3mf")] + ".gcode.3mf"
        return candidate if candidate in _printerFilesByPath(connection) else None

    def _getFilamentMetaData(self, origin, path, plate=1):
        # Printer-storage jobs on a Moonraker printer come with per-tool usage that the
        # connector throws away, so ask Moonraker directly before trusting the metadata
        # below - see _getFilamentFromMoonraker() for why, and
        # https://github.com/OctoPrint/OctoPrint-MoonrakerConnector/issues/4 for when this
        # workaround can be dropped again.
        if origin == FileDestinations.PRINTER and path is not None:
            filament = self._getFilamentFromMoonraker(path)
            if filament is not None:
                return filament

            # The file on printer storage is the job that actually runs, and it carries
            # the sliced per-tool usage itself - in a 3mf's slice_info.config or in plain
            # gcode's footer comments. A connector's own analysis is second-hand by
            # comparison (the bambu one has none at all for plain gcode, the moonraker one
            # collapses every tool onto tool0), so read the file first and fall through to
            # the metadata below only when it yields nothing. The download is cached per
            # file version, so this costs one transfer per slice, not one per call.
            filament = self._getFilamentFromPrinterFile(path, plate)
            if filament is not None:
                return filament

            # a file the printer cannot hand back (a serial printer's SD card) was
            # analysed when it was uploaded through OctoPrint
            printerUploadAnalysis = getattr(self, "_printerUploadAnalysis", None)
            if printerUploadAnalysis is not None:
                filament = printerUploadAnalysis.filamentFor(path)
                if filament is not None:
                    return filament

        candidates = [(origin, path)]
        if origin != FileDestinations.LOCAL and path is not None:
            # gcode analysis results only exist in local storage; printer-storage jobs
            # (e.g. bambu connector) reference a file that was uploaded from local
            candidates.append((FileDestinations.LOCAL, path))
            basename = path.rsplit("/", 1)[-1]
            if basename != path:
                candidates.append((FileDestinations.LOCAL, basename))
            # bambu uploads may wrap gcode into a 3mf container ("X.gcode" ->
            # "X.gcode.3mf")
            if basename.endswith(".3mf"):
                candidates.append((FileDestinations.LOCAL, basename[: -len(".3mf")]))

        for candidateOrigin, candidatePath in candidates:
            try:
                metadata = self._file_manager.get_metadata(candidateOrigin, candidatePath)
            except Exception:
                metadata = None
            if metadata is None:
                self._logger.debug(
                    "no metadata found for '%s:%s'" % (candidateOrigin, candidatePath)
                )
                continue
            # seen for a file on a serial printer's SD card: its metadata carries
            # "analysis": None
            analysis = metadata.get("analysis")
            if isinstance(analysis, dict) and "filament" in analysis:
                if (candidateOrigin, candidatePath) != (origin, path):
                    self._logger.info(
                        "filament metadata for job '%s:%s' resolved via fallback '%s:%s'"
                        % (origin, path, candidateOrigin, candidatePath)
                    )
                return analysis["filament"]

        # no analysis metadata anywhere: read the sliced usage out of a local copy - from
        # the 3mf container's slice_info.config, or from plain gcode's footer comments
        for candidateOrigin, candidatePath in candidates:
            if candidateOrigin != FileDestinations.LOCAL:
                continue
            try:
                pathOnDisk = self._file_manager.path_on_disk(
                    FileDestinations.LOCAL, candidatePath
                )
            except Exception:
                continue
            if pathOnDisk is None or not os.path.exists(pathOnDisk):
                continue
            if candidatePath.lower().endswith(".3mf"):
                filament = self._parseFilamentLengthsFromBambu3mf(pathOnDisk, plate=plate)
            else:
                filament = self._parseFilamentLengthsFromGcodeComments(pathOnDisk)
            if filament is not None:
                self._logger.info(
                    "filament usage for job '%s:%s' parsed from 'local:%s' (plate %s)"
                    % (origin, path, candidatePath, plate)
                )
                return filament

        return None

    def _getFilamentFromMoonraker(self, path):
        """
        Per-tool filament usage for a printer-storage job, read straight from Moonraker.

        OctoPrint-MoonrakerConnector maps a job's filament usage onto tool0
        unconditionally (`connector.py: {"tool0":
        AnalysisFilamentUse(length=f.filament_total)}`) and never reads Moonraker's
        per-extruder breakdown - its InternalFile only carries `filament_total`. On a
        multi-tool printer every job therefore looks like it prints from tool 0: an Orca
        job sliced for the Snapmaker U1's slot 4 emits `T3` and `filament used [mm] =
        0.00, 0.00, 0.00, 21872.80`, yet arrives here as `{"tool0": 21872.8}` - so the
        spool selected for tool 3 reads as "not selected" while tool 0 reads as "in use".

        Moonraker itself has the split all along, as `filament_used_mm` in the file
        metadata, so fetch it from there. Returns None whenever anything is missing or
        unusable, which leaves the existing metadata path (and its tool0 value) in charge.

        Reported upstream as
        https://github.com/OctoPrint/OctoPrint-MoonrakerConnector/issues/4 - once the
        connector reports per-tool usage itself, this whole method and its call in
        _getFilamentMetaData() can go: the normal metadata path then already returns the
        right tools. Check the connector version before removing it, since users on an
        older release still need this.
        """
        connectorParams = self._u1RfidManager._getConnectorParams()
        if connectorParams is None:
            # not a Moonraker printer (or OctoPrint 1.x without connection_state)
            return None

        payload = self._u1RfidManager._httpGet(
            connectorParams["host"],
            connectorParams["port"],
            "/server/files/metadata?filename=%s" % quote(path),
        )
        result = (payload or {}).get("result")
        if not isinstance(result, dict):
            return None

        # The request itself always runs - it is a local call and it is what detects a
        # re-slice. Cached is only the parsed result, keyed by the file's identity so
        # re-slicing to the same name invalidates the entry instead of serving stale
        # tools.
        cacheKey = (connectorParams["host"], connectorParams["port"], path)
        fingerprint = (result.get("modified"), result.get("size"))
        cached = self._moonrakerFilamentCache.get(cacheKey)
        if cached is not None and cached[0] == fingerprint:
            return cached[1]

        usedPerTool = result.get("filament_used_mm")
        if not isinstance(usedPerTool, list) or not usedPerTool:
            # single-extruder slicers omit the breakdown - nothing gained over the
            # connector's own value, so let the normal path handle it
            return None

        # a per-tool diameter list is what turns length into volume; Moonraker reports
        # `filament_diameter` either per tool or as a single value
        diameters = result.get("filament_diameter")
        if not isinstance(diameters, list):
            diameters = [diameters] * len(usedPerTool)

        filament = {}
        for toolIndex, usedLength in enumerate(usedPerTool):
            try:
                usedLength = float(usedLength)
            except (TypeError, ValueError):
                continue
            if usedLength <= 0:
                # tools this job never touches must stay absent, not be reported as 0 -
                # that distinction is what tells allowedToPrint() which tools are in use
                continue
            toolData = {"length": usedLength}
            try:
                radius = float(diameters[toolIndex]) / 2.0
                toolData["volume"] = math.pi * radius * radius * usedLength / 1000.0
            except (TypeError, ValueError, IndexError, ZeroDivisionError):
                pass
            filament["tool%d" % toolIndex] = toolData

        if not filament:
            return None

        self._moonrakerFilamentCache[cacheKey] = (fingerprint, filament)
        self._logger.info(
            "filament usage for job 'printer:%s' read per-tool from Moonraker: %s"
            % (path, {tool: data["length"] for tool, data in filament.items()})
        )
        return filament

    def _resolvePrinterFilePath(self, printerFiles, path):
        """
        Map the job's reported path onto a file that actually exists on printer storage.

        OctoPrint-BambuConnector builds the job path from the printer's `subtask_name`
        and appends ".gcode.3mf" whenever the name does not already end in it
        (connector.py `_update_job_from_state()`). For a job sent as plain gcode that
        yields "X.gcode.3mf" while the file on the SD card is "X.gcode" - the guard above
        it still passes, because the bare subtask name is a substring of the real path.
        Downloading the reported name then fails outright ("There was an error
        downloading file ..."), and the printer's own logs show the same confusion
        ("get_project_info failed ...: File is not a zip file").

        It also knows the job by its name only: a print started from a folder is reported
        without it once it runs, and so is the last job after its file was moved into one.

        So the place the job was started from comes first (_noteStartedFile()), then the
        reported path, then that path without the suffix the connector may have added. Any
        other name is looked up in the folders - but not the job's own file, which may be
        newer than the listing. Returns the path unchanged when nothing better is known,
        which keeps every other connector on its normal path.
        """
        if not printerFiles:
            return path
        candidates = _possibleJobPaths(path)
        isJobFile = _isSameJobPath(path, self._jobFilePath)
        if isJobFile:
            candidates.insert(0, self._jobFilePath)
        resolved = next((name for name in candidates if name in printerFiles), None)
        if resolved is None and isJobFile:
            resolved = self._jobFilePath
        elif resolved is None and "/" not in path:
            resolved = _newestFileNamed(printerFiles, path)
        if resolved is None or resolved == path:
            return path
        self._notePrinterFile(
            "the job 'printer:%s' is the file '%s' on printer storage" % (path, resolved)
        )
        return resolved

    def _notePrinterFile(self, message):
        # the job's file is looked up many times per job
        if message != self._lastPrinterFileNote:
            self._lastPrinterFileNote = message
            self._logger.info(message)

    def _getFilamentFromPrinterFile(self, path, plate):
        connection = getattr(self._printer, "_connection", None)
        if connection is None or not hasattr(connection, "download_printer_file"):
            return None
        capabilities = _storageCapabilitiesOf(connection)
        if capabilities is not None and not getattr(capabilities, "read_file", True):
            # a serial printer's SD card: nothing to download, and no "analysing the
            # printer's file" notice in the browser for it either
            return None

        printerFiles = _printerFilesByPath(connection)
        reportedPath = path
        path = self._resolvePrinterFilePath(printerFiles, reportedPath)

        # downloading from the printer takes seconds, so cache by file fingerprint.
        # This is a lookup in the connector's own file cache, not a network roundtrip -
        # which matters because _readingFilamentMetaData() runs many times per job.
        fingerprint = None
        fileSize = None
        try:
            printerFile = connection.get_printer_file(path)
            fileSize = getattr(printerFile, "size", None)
            fingerprint = (fileSize, getattr(printerFile, "date", None))
        except Exception:
            pass

        cacheKey = (path, plate)
        # a caller that comes while the same file is being read waits for that read and
        # then finds its result in the cache, instead of downloading the file a second
        # time
        with self._printerFileLock(cacheKey):
            filament = self._readPrinterFileFilament(
                connection, printerFiles, path, plate, cacheKey, fingerprint, fileSize
            )
        if (
            filament is None
            and self._resolvePrinterFilePath(printerFiles, reportedPath) != path
        ):
            # the printer did not have it there, and by now another place is known
            return self._getFilamentFromPrinterFile(reportedPath, plate)
        return filament

    def _printerFileLock(self, cacheKey):
        with self._printerFileLocksGuard:
            return self._printerFileLocks.setdefault(cacheKey, threading.Lock())

    def _readPrinterFileFilament(
        self, connection, printerFiles, path, plate, cacheKey, fingerprint, fileSize
    ):
        # the running print's file may be newer than the listing
        isPrinting = self._printJobRunning and path == self._jobFilePath
        isUnlisted = bool(printerFiles) and path not in printerFiles
        cached = self._printerFileFilamentCache.get(cacheKey)
        # without a fingerprint there is no way to tell a re-slice from the cached file,
        # so re-read rather than risk serving usage from a previous version of the job
        isUpToDate = (
            cached is not None and fingerprint is not None and cached[0] == fingerprint
        )
        if isUnlisted and not isPrinting and cached is not None and cached[1] is not None:
            # moved or deleted since: what was read from it still holds for its job
            isUpToDate = True
        if isUpToDate:
            # "is unsliced" is a property of the file and stays cached with it; which
            # sibling sits next to it on storage is not - that one can be deleted or
            # sliced at any time, so look it up again rather than name a stale file
            if len(cached) > 2 and cached[2]:
                self._unslicedJobFile = (
                    path,
                    self._findSlicedCompanionFile(connection, path),
                )
            return cached[1]

        if _isGoneFromPrinter(printerFiles, path) and not isPrinting:
            # the printer names its last job even without its file
            self._missingJobFile = path
            self._notePrinterFile(
                "job file 'printer:%s' is no longer on printer storage, nothing to "
                "download" % path
            )
            return None

        self._sendDataToClient(
            dict(action="printerFileAnalysisStarted", path=path, size=fileSize)
        )
        try:
            try:
                fileObject = connection.download_printer_file(path)
            except Exception as e:
                otherPath = None
                if path == self._jobFilePath and _isRefusedByPrinter(e):
                    # started at the printer from a folder, or moved since
                    otherPath = _newestFileNamed(printerFiles, path)
                if otherPath is not None:
                    self._jobFilePath = otherPath
                else:
                    self._logger.warning(
                        "could not download 'printer:%s' for filament parsing: %s"
                        % (path, e)
                    )
                # remember the failure: _readingFilamentMetaData() runs on every job and
                # settings poll, and without this every one of them retries the download
                if fingerprint is not None:
                    self._printerFileFilamentCache[cacheKey] = (
                        fingerprint,
                        None,
                        False,
                    )
                return None

            if path.lower().endswith(".3mf"):
                filament = self._parseFilamentLengthsFromBambu3mf(fileObject, plate=plate)
                if filament is None and self._is3mfWithoutSliceData(fileObject):
                    # not "metadata is still being processed" but "there is nothing to
                    # process" - record it so the print dialog can say so
                    self._unslicedJobFile = (
                        path,
                        self._findSlicedCompanionFile(connection, path),
                    )
                    self._logger.warning(
                        "job file 'printer:%s' carries no sliced data (project file, not "
                        "a "
                        "sliced job)%s"
                        % (
                            path,
                            (
                                ""
                                if self._unslicedJobFile[1] is None
                                else "; sliced sibling on storage: '%s'"
                                % self._unslicedJobFile[1]
                            ),
                        )
                    )
            else:
                # plain gcode sent straight to printer storage: the sliced usage only
                # survives in the slicer's footer comments
                filament = self._parseFilamentLengthsFromGcodeComments(fileObject)
        finally:
            self._sendDataToClient(dict(action="printerFileAnalysisFinished", path=path))
        self._printerFileFilamentCache[cacheKey] = (
            fingerprint,
            filament,
            self._unslicedJobFile is not None,
        )
        if filament is not None:
            self._logger.info(
                "filament usage for job 'printer:%s' parsed from downloaded file (plate "
                "%s): %s" % (path, plate, {t: d["length"] for t, d in filament.items()})
            )
        return filament

    def _readingFilamentMetaData(self):
        filamentLengthPresentInMeta = False
        self.metaDataFilamentLengths = []
        # re-derived below for whatever job is current now, so a hint never outlives the
        # file it was raised for
        self._unslicedJobFile = None
        self._missingJobFile = None

        origin, path = self._getCurrentJobFileLocation()
        if origin is None or path is None:
            # the usual idle state, not a fault: the file list changed or a job was
            # deselected while nothing is selected (every SD transfer does both)
            self._logger.debug("no job selected, nothing to read the filament usage from")
            return False

        currentJob = getattr(self._printer, "current_job", None)
        plate = getattr(currentJob, "plate", 1) if currentJob is not None else 1

        # taken before the lookup: an analysis that lands while the lookup runs was not
        # missing either - the next check finds it
        uploadAnalysisWasPending = self._uploadAnalysisStillRunning(origin, path)
        filamentMetaData = self._getFilamentMetaData(origin, path, plate=plate)
        if filamentMetaData is None:
            if uploadAnalysisWasPending or self._uploadAnalysisStillRunning(origin, path):
                # OctoPrint selects a file on a serial printer's SD card as the job the
                # moment its transfer starts - before the FILE_ADDED that starts the
                # uploaded copy's analysis - so the selection checks find nothing yet.
                # That is not missing metadata, it is on its way.
                self._logger.debug(
                    "filament usage of 'printer:%s' is still being analysed from the "
                    "upload" % path
                )
                return False
            if self._missingJobFile is not None:
                # nothing to analyse, and noted by the lookup already
                return False
            self._logger.warning(
                "calculating filament aborted because filament analysis metadata was "
                "missing for '%s:%s'" % (origin, path)
            )
            return False

        for toolName, toolData in filamentMetaData.items():
            toolIndex = int(toolName[4:])
            self.metaDataFilamentLengths += [0.0] * (
                toolIndex + 1 - len(self.metaDataFilamentLengths)
            )
            self.metaDataFilamentLengths[toolIndex] = toolData["length"]
            filamentLengthPresentInMeta = True

        self._lastSlicedLengths = (path, self.metaDataFilamentLengths)
        return filamentLengthPresentInMeta

    def _uploadAnalysisStillRunning(self, origin, path):
        printerUploadAnalysis = getattr(self, "_printerUploadAnalysis", None)
        return (
            printerUploadAnalysis is not None
            and origin == FileDestinations.PRINTER
            and printerUploadAnalysis.isAnalysisPending(path)
        )

    def _evaluateRequiredWeight(self, selectedSpools, forToolIndex=None, warnUser=False):

        self._readingFilamentMetaData()
        metaDataMissing = len(self.metaDataFilamentLengths) <= 0
        someAttributesMissing = False
        overallNotEnough = False
        requiredWeightResultDict = {
            "metaDataMissing": metaDataMissing,
            "warnUser": warnUser,
            "attributesMissing": someAttributesMissing,
            "notEnough": overallNotEnough,
            "detailedSpoolResult": [],
        }
        if metaDataMissing:
            # distinguish "not processed yet" from "nothing to process": an unsliced
            # project file will never gain a filament figure, so telling the user to wait
            # would be wrong
            if self._unslicedJobFile is not None:
                requiredWeightResultDict["jobFileNotSliced"] = True
                requiredWeightResultDict["jobFilePath"] = self._unslicedJobFile[0]
                requiredWeightResultDict["slicedJobFilePath"] = self._unslicedJobFile[1]
            return requiredWeightResultDict

        isRunning = self._printer.is_printing() or self._printer.is_paused()
        # loop over all tools
        for toolIndex, slicedLength in enumerate(self.metaDataFilamentLengths):
            if forToolIndex is not None and forToolIndex != toolIndex:
                continue
            filamentLength = slicedLength
            if isRunning:
                # a print whose connection was lost needs only what is not booked yet
                filamentLength = max(
                    0.0, slicedLength - self._interruptedPrint.bookedLength(toolIndex)
                )
            selectedSpool = (
                selectedSpools[toolIndex] if toolIndex < len(selectedSpools) else None
            )

            if selectedSpool is not None:
                diameter = selectedSpool.diameter
                density = selectedSpool.density
                totalWeight = selectedSpool.totalWeight
                usedWeight = selectedSpool.usedWeight

                # need attributes present: diameter, density, totalWeight
                missing_fields = []
                if diameter is None:
                    missing_fields.append("diameter")
                if density is None:
                    missing_fields.append("density")
                if totalWeight is None:
                    missing_fields.append("total weight")
                if usedWeight is None:
                    usedWeight = 0.0

                if missing_fields:
                    if warnUser:
                        self._sendMessageToClient(
                            "warning",
                            "Filament prediction not possible!",
                            "Following fields not set in Spool '%s' (in tool %d): %s"
                            % (
                                selectedSpool.displayName,
                                toolIndex,
                                ", ".join(missing_fields),
                            ),
                        )
                    someAttributesMissing = True
                else:
                    not_a_number_fields = []
                    try:
                        diameter = float(diameter)
                    except ValueError:
                        not_a_number_fields.append("diameter")
                    try:
                        density = float(density)
                    except ValueError:
                        not_a_number_fields.append("density")
                    try:
                        totalWeight = float(totalWeight)
                    except ValueError:
                        not_a_number_fields.append("totalweight")
                    try:
                        usedWeight = float(usedWeight)
                    except ValueError:
                        not_a_number_fields.append("used weight")

                    if not_a_number_fields:
                        if warnUser:
                            self._sendMessageToClient(
                                "warning",
                                "Filament prediction not possible!",
                                "One of the needed fields are not a number in Spool '%s' "
                                "(in tool %d): %s"
                                % (
                                    selectedSpool.displayName,
                                    toolIndex,
                                    ", ".join(not_a_number_fields),
                                ),
                            )
                        someAttributesMissing = True
                    else:
                        # Benötigtes Gewicht = gewicht(geplante länge, durchmesser,
                        # dichte)
                        requiredWeight = self._calculateWeight(
                            filamentLength, diameter, density
                        )

                        # saveSpool() stores what is left with every save; only a row
                        # nobody saved since that column exists has none
                        remainingWeight = selectedSpool.remainingWeight
                        if remainingWeight is None:
                            remainingWeight = Transformer.calculateRemainingWeight(
                                usedWeight, totalWeight
                            )

                        safetyLengthInMM = self._settings.get_int(
                            [SettingsKeys.SETTINGS_KEY_SAFETY_LENGTH]
                        )
                        if safetyLengthInMM != 0:
                            safetyRequiredWeight = self._calculateWeight(
                                safetyLengthInMM, diameter, density
                            )
                            self._logger.info(
                                "safetyWeight '"
                                + str(safetyRequiredWeight)
                                + "' from safetyLengthInMM '"
                                + str(safetyLengthInMM)
                                + "' calculated"
                            )
                            requiredWeight = requiredWeight + safetyRequiredWeight

                        self._logger.info(
                            "tool"
                            + str(toolIndex)
                            + ", requiredWeight '"
                            + str(requiredWeight)
                            + "',  remainingWeight '"
                            + str(remainingWeight)
                            + "'"
                        )

                        notEnough = False
                        if remainingWeight < requiredWeight and requiredWeight > 0:
                            self._logger.info("Filament not enough!")
                            if warnUser:
                                self._sendMessageToClient(
                                    "warning",
                                    "Filament not enough!",
                                    "Required on tool %d: %dg, available from Spool "
                                    "'%s': '%dg'"
                                    % (
                                        toolIndex,
                                        requiredWeight,
                                        selectedSpool.displayName,
                                        remainingWeight,
                                    ),
                                )
                            notEnough = True
                            overallNotEnough = True

                        detailedSpoolResultItem = {
                            "toolIndex": toolIndex,
                            "requiredWeight": requiredWeight,
                            "requiredLength": filamentLength,
                            "remainingWeight": remainingWeight,
                            "diameter": diameter,
                            "density": density,
                            "notEnough": notEnough,
                            "spoolSelected": True,
                            "spoolName": selectedSpool.displayName,
                        }
                        requiredWeightResultDict["detailedSpoolResult"].append(
                            detailedSpoolResultItem
                        )
            else:
                # No selected spool for this tool-index, just create a simple entry
                detailedSpoolResultItem = {
                    "toolIndex": toolIndex,
                    "requiredLength": filamentLength,
                    "spoolSelected": False,
                    "spoolName": "not selected",
                }
                requiredWeightResultDict["detailedSpoolResult"].append(
                    detailedSpoolResultItem
                )
                pass

        requiredWeightResultDict["attributesMissing"] = someAttributesMissing
        requiredWeightResultDict["notEnough"] = overallNotEnough

        return requiredWeightResultDict

    def _calculateWeight(self, length, diameter, density):
        radius = diameter / 2.0
        volume = length * math.pi * (radius * radius) / 1000
        result = volume * density
        return result

    def _buildDatabaseSettingsFromPluginSettings(self):
        databaseSettings = DatabaseManager.DatabaseSettings()
        databaseSettings.useExternal = self._settings.get(
            [SettingsKeys.SETTINGS_KEY_DATABASE_USE_EXTERNAL]
        )
        databaseSettings.type = self._settings.get(
            [SettingsKeys.SETTINGS_KEY_DATABASE_TYPE]
        )
        databaseSettings.host = self._settings.get(
            [SettingsKeys.SETTINGS_KEY_DATABASE_HOST]
        )
        databaseSettings.port = self._settings.get_int(
            [SettingsKeys.SETTINGS_KEY_DATABASE_PORT]
        )
        databaseSettings.name = self._settings.get(
            [SettingsKeys.SETTINGS_KEY_DATABASE_NAME]
        )
        databaseSettings.user = self._settings.get(
            [SettingsKeys.SETTINGS_KEY_DATABASE_USER]
        )
        databaseSettings.password = self._settings.get(
            [SettingsKeys.SETTINGS_KEY_DATABASE_PASSWORD]
        )
        pluginDataBaseFolder = self.get_plugin_data_folder()
        databaseSettings.baseFolder = pluginDataBaseFolder
        databaseSettings.fileLocation = (
            self._databaseManager.buildDefaultDatabaseFileLocation(
                databaseSettings.baseFolder
            )
        )

        return databaseSettings

    def _applyG90Setting(self):
        # whether G90/G91 switch the extruder as well - a setting of OctoPrint's own
        g90InfluencesExtruder = self._settings.global_get_boolean(
            ["feature", "g90InfluencesExtruder"]
        )
        self.myFilamentOdometer.set_g90_extruder(g90InfluencesExtruder)
        self._printerUploadAnalysis.set_g90_extruder(g90InfluencesExtruder)

    def _beginPrintJob(self, payload):
        self.alreadyCanceled = False
        self._printJobRunning = True
        self._printerWasIdle = False
        self._startedOnIdlePrinter = self._printerState == "OPERATIONAL"
        self._pausedProgress = None
        self._noteStartedFile(payload)
        self._on_printJobStarted()

    def _on_printJobStarted(self):
        # starting new print

        if self._countedPrint != "sent":
            self.myFilamentOdometer.start_count()
            self._isStreamedPrint = False
        self._countedPrint = "reported"
        self._slicedUsageAlreadyBooked = False
        self._printJobStartedTimestamp = time.time()
        self._printJobStartFileLocation = self._getCurrentJobFileLocation()
        self._moonrakerUsageBooked = 0.0
        self._printJobEndFilePosition = (None, None)
        self._sdPositionUsageBooked = False
        self._printJobEndProgress = None
        self._progressUsageBooked = False
        self._lastSdStatusReport = (None, None)
        self._printJobUsageReported = False
        self._printJobUsagePerTool = {}

        # Both are kept for the end of the print: the database may be out of reach by
        # then, and a file missing from the printer's listing is only read while it
        # prints.
        self.loadSelectedSpools()
        self._readingFilamentMetaData()
        self._startReadingToolRuns()

    # a print reported as started again this soon, before it printed, is the same print
    SECOND_START_SECONDS = 600.0

    def _noteStartedFile(self, payload):
        """
        Keeps where the print's file lies on the printer. A connector may report the start
        twice, the second time without the file's folder, and a print started at the
        printer under the name of the previous job.
        """
        startedPath = payload.get("path")
        path = self._getCurrentJobFileLocation()[1]
        if path is None or _isSameJobPath(path, startedPath):
            path = startedPath
        isSecondStart = (
            not self._jobHasPrinted
            and self._printJobStartedTimestamp is not None
            and time.time() - self._printJobStartedTimestamp < self.SECOND_START_SECONDS
            and _isSameJobPath(path, self._jobFilePath)
        )
        if not isSecondStart:
            self._jobFilePath = path
        self._jobHasPrinted = False
        # a file the listing does not have may be a new one of a known name
        self._printerFileFilamentCache = {
            cacheKey: entry
            for cacheKey, entry in list(self._printerFileFilamentCache.items())
            if entry[0] != (None, None)
        }

    def _noteSelectedFile(self, payload):
        # A user selects a file, a connector names the printer's job. If that is not the
        # job known here, only a running print's file is where it is said to be.
        path = payload.get("path")
        if payload.get("owner"):
            self._jobFilePath = path
        elif not _isSameJobPath(path, self._jobFilePath):
            self._jobFilePath = path if self._printJobRunning else None
        if not path or path == self.UNKNOWN_FILE or path.startswith("/"):
            # No file yet: an absolute path is internal to the printer. The bambu
            # connector has it until it has listed the printer's files.
            return
        if not _hasSameFileName(path, self._interruptedPrint.path):
            # The printer has another file by now. If the same one is printed anew,
            # on_print_progress() or _noteMoonrakerPrintStart() notice it.
            self._interruptedPrint.forget()
        if (
            self._printJobRunning
            and not payload.get("owner")
            and not _isSameJobPath(path, self._printJobStartFileLocation[1])
        ):
            # started at the printer: the connector did not know the file at the start
            self._printJobStartFileLocation = (payload.get("origin"), path)

    # OctoPrint's printer states of a print, from its start to its end
    PRINTING_STATES = (
        "STARTING",
        "PRINTING",
        "PAUSING",
        "PAUSED",
        "RESUMING",
        "FINISHING",
        "CANCELLING",
    )
    # the file of a print started at the printer, until the bambu connector knows it
    UNKNOWN_FILE = "???"

    def _isRunningPrintJobStartedAgain(self):
        # Some connectors (bambu) report a resumed print as started again, and everything
        # twice while a lost connection lingers. Without the printer being idle in between
        # it is the same job: its start time and bookings have to survive that, or its
        # report no longer matches the job.
        if not self._printJobRunning or self._printerWasIdle:
            return False
        known = self._printJobStartFileLocation[1]
        current = self._getCurrentJobFileLocation()[1]
        return self.UNKNOWN_FILE in (known, current) or _isSameJobPath(current, known)

    def _notePrinterState(self, stateId):
        """
        Follows a pause by the printer's state, which every connector reports, while some
        (bambu) send no PRINT_PAUSED - and no end event at all for a print that is
        canceled during a pause. Such a print is booked here: any other connector goes
        through CANCELLING and reports the end before the printer is OPERATIONAL again.
        """
        if (
            stateId == "PRINTING"
            and self._printerWasIdle
            and self._isMoonrakerConnection()
        ):
            # Started at the printer: the Moonraker connector does not report the start of
            # such a print. For a serial printer it would be an upload to its SD card.
            self._beginPrintJob({})
            # Nor does it reset the progress. Klipper tells one when the file goes on
            # after its start macro, that is when the printer has heated up.
            self._isProgressOutdated = True
            if self._interruptedPrint.path is not None:
                self._noteMoonrakerPrintStart(self._moonrakerPrintStats())
        wasPrinting = self._printerState in self.PRINTING_STATES
        if (
            stateId in ("STARTING", "PRINTING")
            and (not wasPrinting or self._usageCountedSince is None)
        ) or (stateId == "PAUSED" and not wasPrinting and not self._printJobRunning):
            # A new print, one that goes on after its pause was booked, or one that is
            # paused already when OctoPrint connects. The events do not tell: the
            # Moonraker connector sends no PRINT_STARTED for a print that was started at
            # the printer, the bambu connector also sends it for one that goes on, and so
            # does OctoPrint for one that is restarted out of a pause.
            self._usageCountedSince = time.time()
        self._printerState = stateId
        wasPaused = self._printerPaused
        self._printerPaused = stateId == "PAUSED"
        if stateId == "PRINTING":
            self._jobHasPrinted = True
        if stateId not in self.PRINTING_STATES:
            self._printerWasIdle = True
        if self._printerPaused:
            # Gone once the printer has dropped the job. After a lost connection the bambu
            # connector tells none for a paused print: then it is what it was before.
            completion = self._printerCompletion()
            if completion is not None:
                self._pausedProgress = completion
        elif wasPaused and stateId == "OPERATIONAL" and self._printJobRunning:
            self._logger.info("The print was canceled during a pause")
            self._printJobRunning = False
            self.alreadyCanceled = True
            self._on_printJobFinished("canceled", {"progress": self._pausedProgress})

    def _endedBeforePrinting(self):
        """
        Whether the job ends without having printed. A connector may report the end of the
        print before as the end of a new one, however long the printer takes to begin.
        Only for a print that started on an idle printer: others may have printed before.
        """
        return (
            self._startedOnIdlePrinter
            and not self._jobHasPrinted
            and self._printJobStartedTimestamp is not None
            and time.time() - self._printJobStartedTimestamp < self.SECOND_START_SECONDS
        )

    def on_print_progress(self, storage, path, progress):
        """Notice when the printer starts anew since the connection was lost."""
        # Other plugins may hold a report up: as long as the connection is not back, it is
        # one from before the loss. The events that tell of the return may still wait.
        if not self._printer.is_closed_or_error():
            if progress < 100:
                # else it may be told once more for the print before
                self._isProgressOutdated = False
            self._interruptedPrint.noteProgress(progress)

    def _printJobFileLocation(self):
        # The job being booked: the current one while the printer still reports it, else
        # the one this job started with - a connector may clear the job before its end
        # event.
        origin, path = self._getCurrentJobFileLocation()
        if origin is not None and path is not None:
            return origin, path
        return self._printJobStartFileLocation

    def _printJobIdentity(self):
        # which job a print_job_usage_booked report belongs to, so a consumer can match it
        # without guessing from timing
        origin, path = self._printJobFileLocation()
        printStartDateTime = None
        if self._printJobStartedTimestamp is not None:
            printStartDateTime = datetime.fromtimestamp(
                self._printJobStartedTimestamp
            ).isoformat()
        return {
            "origin": origin,
            "path": path,
            "name": path.rsplit("/", 1)[-1] if path else None,
            "printStartDateTime": printStartDateTime,
        }

    def _moonrakerPrintStats(self):
        # what Klipper tells of its print, empty if it cannot be asked
        connectorParams = self._u1RfidManager._getConnectorParams()
        if connectorParams is None:
            return {}
        payload = self._u1RfidManager._httpGet(
            connectorParams["host"],
            connectorParams["port"],
            "/printer/objects/query?print_stats="
            "filament_used,filename,state,total_duration",
        )
        printStats = (((payload or {}).get("result") or {}).get("status") or {}).get(
            "print_stats"
        )
        return printStats if isinstance(printStats, dict) else {}

    def _noteMoonrakerPrintStart(self, printStats):
        # Klipper's count starts with its print: if that was after the connection was
        # lost, it does not hold what was booked then.
        totalDuration = printStats.get("total_duration")
        if isinstance(totalDuration, (int, float)):
            self._interruptedPrint.noteStart(time.time() - totalDuration)

    # print_stats states in which Klipper's filament count for the job is final
    MOONRAKER_FINISHED_PRINT_STATES = ("complete", "cancelled", "error")

    def _readMoonrakerFilamentUsed(self, path):
        """
        The filament a job on a Moonraker printer has actually extruded, in mm, as Klipper
        counts it (print_stats.filament_used) - or None. `path` is the name Klipper prints
        the job under, see _moonrakerJobFilename().

        Such jobs stream nothing through OctoPrint, so the odometer stays at 0. The sliced
        length stood in for it, but only for a successful job: a canceled or failed one
        was booked as nothing at all, however much it had extruded. Klipper counts every
        job up to its end, whichever end that is, and holds the count until the next job
        starts.

        The count has to be final and this job's: print_stats must report a finished state
        and this job's file, or the value belongs to the previous or the next job.
        """
        printStats = self._moonrakerPrintStats()
        if not printStats:
            return None
        if printStats.get("filename") != path:
            self._logger.info(
                "Moonraker reports '%s', not this job's '%s' - its filament count is not "
                "used" % (printStats.get("filename"), path)
            )
            return None
        if printStats.get("state") not in self.MOONRAKER_FINISHED_PRINT_STATES:
            self._logger.info(
                "Moonraker reports the job as '%s' - its filament count is not final yet"
                % printStats.get("state")
            )
            return None
        try:
            filamentUsed = float(printStats.get("filament_used"))
        except (TypeError, ValueError):
            return None
        if filamentUsed < 0.0:
            return None
        self._noteMoonrakerPrintStart(printStats)
        return filamentUsed

    @staticmethod
    def _moonrakerJobFilename(origin, path):
        # The name Klipper prints a job under (print_stats.filename), or None. A file from
        # printer storage keeps its path. A file from OctoPrint's own storage is uploaded
        # first and printed as ".octoprint/<file name>" - OctoPrint-MoonrakerConnector,
        # start_print(); seen that way in Moonraker's job history.
        if path is None:
            return None
        if origin == FileDestinations.LOCAL:
            return ".octoprint/" + path.rsplit("/", 1)[-1]
        if origin == getattr(FileDestinations, "PRINTER", None):
            return path
        return None

    def _slicedLengthsPerTool(self, origin, path):
        # the job's sliced length per tool index, 0.0 for tools it does not use
        lastPath, lastLengths = self._lastSlicedLengths
        if not _hasSameFileName(path, lastPath):
            lastLengths = []
        if lastLengths and self._getCurrentJobFileLocation()[1] is None:
            # The printer has dropped the job, so its plate is not known any more. And if
            # the connection is lost, all that can be read is a file of that name in
            # OctoPrint's uploads, which may be another version.
            return list(lastLengths)
        lengths = []
        for toolName, toolData in (
            self.api_getJobFilamentUsage(origin, path) or {}
        ).items():
            toolIndex = int(toolName[4:])
            lengths += [0.0] * (toolIndex + 1 - len(lengths))
            lengths[toolIndex] = float(toolData["length"])
        return lengths or list(lastLengths)

    def _startReadingToolRuns(self):
        """
        Reads in the background which tool the starting job's file extrudes with, for the
        split of Klipper's count at the job's end - see _splitKlipperCount(). At the
        start, because the file takes a while on a Raspberry Pi and may be replaced while
        the job prints. Returns the thread, or None where there is nothing to split.
        """
        self._jobToolRuns = {}
        usedTools = [length for length in self.metaDataFilamentLengths if length > 0.0]
        if len(usedTools) < 2 or not self._isMoonrakerConnection():
            return None
        thread = threading.Thread(
            target=self._readToolRuns,
            args=(self._jobToolRuns, *self._printJobStartFileLocation),
            name="SpoolManager-ToolRuns",
            daemon=True,
        )
        thread.start()
        return thread

    def _readToolRuns(self, jobToolRuns, origin, path):
        # writes to the dict of the job it was started for, so that one that ends late
        # does not touch the next job
        startedAt = time.time()
        try:
            with self._openJobFile(origin, path) as gcodeFile:
                toolRuns = ToolRuns.read(gcodeFile)
        except Exception as e:
            self._logger.info(
                "could not read which tool '%s:%s' extrudes with, a split of Klipper's "
                "count will follow the sliced shares: %s" % (origin, path, e)
            )
            return
        if toolRuns.total <= 0.0:
            return
        jobToolRuns["runs"] = toolRuns
        self._logger.info(
            "read which tool '%s:%s' extrudes with in %.1fs"
            % (origin, path, time.time() - startedAt)
        )

    def _openJobFile(self, origin, path):
        # the job's G-code, to be read line by line as bytes
        if origin == FileDestinations.LOCAL:
            return open(
                self._file_manager.path_on_disk(FileDestinations.LOCAL, path), "rb"
            )
        return self._printer._connection.download_printer_file(path)

    def _splitKlipperCount(self, filamentUsed, printStatus, slicedLengths):
        """
        Splits what Klipper counted and is not booked yet onto the tools: ({toolIndex:
        length}, whether that is what each tool extruded rather than an estimate).

        The job's file tells which tool extruded up to the count. Without it only the
        sliced shares of the whole job are known, and a job that ended early may be far
        from them: the tool of the first layers has done most of its work by then.
        """
        toolRuns = self._jobToolRuns.get("runs")
        if toolRuns is None:
            shares = slicedLengths
            isExact = len(slicedLengths) == 1
        elif printStatus == "success" and filamentUsed < 0.99 * toolRuns.total:
            # printed to the end and yet less than the file holds: objects were skipped,
            # and nothing tells which tool would have printed them
            shares = toolRuns.lengthsUpTo(toolRuns.total)
            isExact = False
        else:
            shares = None
            isExact = True

        def lengthsUpTo(count):
            if shares is None:
                return toolRuns.lengthsUpTo(count)
            return splitByShares(count, shares)

        booked = lengthsUpTo(self._moonrakerUsageBooked)
        split = {
            toolIndex: length - booked.get(toolIndex, 0.0)
            for toolIndex, length in lengthsUpTo(filamentUsed).items()
        }
        # less than this is only what is left of the rounding
        return {tool: length for tool, length in split.items() if length > 0.001}, isExact

    def _moonrakerUsagePerTool(self, printStatus):
        """
        What Klipper counted for the ending job and is not booked yet, split onto the
        tools:
        (filamentUsed, {toolIndex: length}, source) - or None, which leaves the odometer
        and the sliced fallback in charge.

        Klipper keeps one count for the whole job and none per extruder. For a job on
        several tools the file tells which of them extruded it ("moonraker"); without the
        file the split is an estimate ("moonrakerEstimated") - see _splitKlipperCount().

        A job from OctoPrint's own storage is counted the same way: the connector hands
        the file to Klipper whole, so the odometer counts nothing for it either.
        """
        origin, path = self._printJobFileLocation()
        klipperFilename = self._moonrakerJobFilename(origin, path)
        if klipperFilename is None:
            return None
        filamentUsed = self._readMoonrakerFilamentUsed(klipperFilename)
        if filamentUsed is None:
            return None
        slicedLengths = {
            toolIndex: length
            for toolIndex, length in enumerate(self._slicedLengthsPerTool(origin, path))
            if length > 0.0
        }
        if not slicedLengths:
            # nothing says which tool extruded it
            return None

        notBookedYet = filamentUsed - self._moonrakerUsageBooked
        if notBookedYet <= 0.0:
            # the job's end reported again - its count is booked already
            return filamentUsed, {}, None
        split, isExact = self._splitKlipperCount(filamentUsed, printStatus, slicedLengths)
        source = "moonraker" if isExact else "moonrakerEstimated"
        self._logger.info(
            "Klipper counted %.1fmm for job '%s:%s', booking %.1fmm (%s): %s"
            % (
                filamentUsed,
                origin,
                path,
                notBookedYet,
                source,
                {"tool%d" % index: round(length, 2) for index, length in split.items()},
            )
        )
        return filamentUsed, split, source

    def _jobEndFilePosition(self, payload):
        """
        (position in the job's file, the file's size) as of this job end: from the event's
        payload - PRINT_CANCELLED and PRINT_PAUSED carry the position - else from the
        printer's progress data, else from the last SD status report the printer sent.
        A PRINT_FAILED on an error carries no position, and OctoPrint has deselected the
        job by the time it reaches us, so a printer that died mid-print only leaves the
        last report.
        """
        filePosition = size = None
        if payload:
            filePosition = payload.get("fileposition")
            size = payload.get("size")
        if filePosition is None:
            try:
                currentData = self._printer.get_current_data() or {}
                filePosition = (currentData.get("progress") or {}).get("filepos")
                if size is None:
                    size = ((currentData.get("job") or {}).get("file") or {}).get("size")
            except Exception:
                self._logger.debug(
                    "Could not read the job's file position", exc_info=True
                )
        if filePosition is None:
            filePosition, reportedSize = self._lastSdStatusReport
            if size is None:
                size = reportedSize
        return filePosition, size

    def _sdPositionUsagePerTool(self):
        """
        What a serial printer printed from its SD card before the job ended early, per
        tool: (file position, {toolIndex: length}, source) - or None, which leaves the
        sliced fallback (and so nothing, for an unfinished job) in charge.

        The printer prints such a job by itself, so neither the odometer nor a connector
        can say what was extruded. The position in the file it reported last (M27) is
        mapped onto the extrusion counted when the file was uploaded - exact at the
        support points, linear in between, and ahead of the nozzle by what the firmware
        had buffered: an estimate ("sdPositionEstimated").
        """
        if self._sdPositionUsageBooked:
            # the job's end reported again - booked already
            return None
        printerUploadAnalysis = getattr(self, "_printerUploadAnalysis", None)
        filePosition, size = self._printJobEndFilePosition
        if printerUploadAnalysis is None or filePosition is None:
            return None
        origin, path = self._printJobFileLocation()
        if origin != FileDestinations.PRINTER or path is None:
            return None
        usage = printerUploadAnalysis.usageAtPosition(path, filePosition, size)
        if usage is None:
            return None
        split = {int(toolName[4:]): data["length"] for toolName, data in usage.items()}
        self._logger.info(
            "job 'printer:%s' ended at byte %s of %s, booking the extrusion sliced up to "
            "there (sdPositionEstimated): %s"
            % (
                path,
                filePosition,
                size,
                {"tool%d" % index: round(length, 2) for index, length in split.items()},
            )
        )
        return filePosition, split, "sdPositionEstimated"

    def _jobEndProgress(self, payload):
        """
        How far the job got when it ended, 0.0-1.0, or None: the event's progress
        (OctoPrint 2 adds it to PRINT_CANCELLED as a whole percentage), else the printer's
        completion (a percentage as well).
        """
        if self._isProgressOutdated:
            return None
        percent = payload.get("progress") if payload else None
        if _isConnectionLost(payload) and isinstance(percent, float) and percent <= 1.0:
            # only this event has the progress as the fraction OctoPrint keeps
            return percent
        if percent is None:
            percent = self._printerCompletion()
        try:
            progress = float(percent) / 100.0
        except (TypeError, ValueError):
            return None
        return min(max(progress, 0.0), 1.0)

    def _printerCompletion(self):
        # the printer's completion of the job in percent, or None
        try:
            return ((self._printer.get_current_data() or {}).get("progress") or {}).get(
                "completion"
            )
        except Exception:
            self._logger.debug("Could not read the job's progress", exc_info=True)
            return None

    def _progressUsagePerTool(self):
        """
        What a job printed before it ended early, per tool, estimated from how far it got:
        (progress, {toolIndex: length}, source) - or None.

        The last resort for a job the printer runs by itself (a Bambu printer, for one)
        where neither Klipper's count nor an SD file position is available: the sliced
        length scaled by the progress the printer reported ("progressEstimated"). Only
        when nothing was counted for the job at all, so a job streamed through OctoPrint
        keeps its odometer value.
        """
        if self._progressUsageBooked:
            # the job's end reported again - booked already
            return None
        progress = self._printJobEndProgress
        if progress is None or progress <= 0.0:
            return None
        if any(self._printJobUsagePerTool.values()):
            # an earlier commit of this job (a pause) booked counted usage already
            return None
        try:
            extrusions = self.myFilamentOdometer.getExtrusionAmount() or []
        except Exception:
            extrusions = []
        if any((length or 0.0) > 0.0 for length in extrusions):
            return None
        origin, path = self._printJobFileLocation()
        split = {
            toolIndex: length * progress
            for toolIndex, length in enumerate(self._slicedLengthsPerTool(origin, path))
            if length > 0.0
        }
        if not split:
            return None
        self._logger.info(
            "job '%s:%s' ended at %.1f%%, booking that share of its sliced usage "
            "(progressEstimated): %s"
            % (
                origin,
                path,
                progress * 100.0,
                {"tool%d" % index: round(length, 2) for index, length in split.items()},
            )
        )
        return progress, split, "progressEstimated"

    def _logToolWithoutSpool(self, toolIndex, externalUsage, jobSlicedLengths):
        """
        Log a tool that has no spool selected when a job's usage is booked.

        A printer lists all of its tools and a job mostly uses only some of them - on a
        four-tool printer, a job on tool 3 left three of these behind at every end. Only a
        tool the job put filament through is worth a warning: that usage has no spool to
        go to and is lost.
        """
        try:
            extrudedLength = self.myFilamentOdometer.getExtrusionAmount()[toolIndex]
        except (KeyError, IndexError):
            extrudedLength = None

        if extrudedLength is not None and extrudedLength > 0.0:
            usage = "%.1fmm extruded" % extrudedLength
        elif externalUsage is not None and toolIndex in externalUsage[1]:
            usage = "%.1fmm %s (%s)" % (
                externalUsage[1][toolIndex],
                (
                    "counted by Klipper"
                    if str(externalUsage[2]).startswith("moonraker")
                    else (
                        "printed up to the reported progress"
                        if externalUsage[2] == "progressEstimated"
                        else "printed up to the reported file position"
                    )
                ),
                externalUsage[2],
            )
        elif toolIndex < len(jobSlicedLengths) and jobSlicedLengths[toolIndex] > 0.0:
            usage = "job is sliced for %.1fmm on this tool" % jobSlicedLengths[toolIndex]
        else:
            self._logger.debug(
                "Tool %d: no spool selected and no usage of this job to book on it"
                % toolIndex
            )
            return

        self._logger.warning(
            "Tool %d: %s, but no spool is selected - this usage is not booked"
            % (toolIndex, usage)
        )

    # assign the current extrusion to the current selected spools

    # connectors can fire spurious PRINT_DONE events seconds after the job kickoff
    # (state bounces); no real print finishes this quickly
    MINIMUM_PRINT_DURATION_FOR_SLICED_USAGE = 60

    def commitOdometerData(self, printStatus=None, printDuration=None):
        """Book the filament used by the print to the selected spools.

        Uses the sliced lengths when they are plausible, else the measured extrusion.

        Args:
            printStatus: Final print status.
            printDuration: Print duration in seconds.

        Returns:
            What was booked without being counted by the odometer, by the index of the
            tool.
        """
        uncountedLengths = {}
        reload = False
        slicedLengthsRead = False
        slicedUsageBooked = False
        # What the odometer did not count of a streamed print was not extruded.
        slicedUsagePlausible = not self._isStreamedPrint and (
            printDuration is None
            or printDuration >= self.MINIMUM_PRINT_DURATION_FOR_SLICED_USAGE
        )
        # Klipper's own count of a job on a Moonraker printer, read once at the job's end,
        # whichever end it is - see _moonrakerUsagePerTool(). The same guard against a
        # spurious end event applies as to the sliced fallback below.
        moonrakerUsage = None
        if printStatus in ("success", "failed", "canceled") and slicedUsagePlausible:
            try:
                moonrakerUsage = self._moonrakerUsagePerTool(printStatus)
            except Exception:
                # must not cost the booking itself - odometer and sliced fallback still
                # work
                self._logger.exception("Reading Klipper's filament count failed")
        # A serial printer's SD job that ended early: the same guard, and only where
        # Klipper has nothing to say - see _sdPositionUsagePerTool(). A finished one
        # books the sliced plan below, as before.
        sdPositionUsage = None
        if (
            moonrakerUsage is None
            and printStatus in ("failed", "canceled")
            and slicedUsagePlausible
        ):
            try:
                sdPositionUsage = self._sdPositionUsagePerTool()
            except Exception:
                self._logger.exception(
                    "Estimating the usage from the SD file position failed"
                )
        # Anything else that ran by itself and ended early: its reported progress - see
        # _progressUsagePerTool().
        progressUsage = None
        if (
            moonrakerUsage is None
            and sdPositionUsage is None
            and printStatus in ("failed", "canceled")
            and slicedUsagePlausible
        ):
            try:
                progressUsage = self._progressUsagePerTool()
            except Exception:
                self._logger.exception("Estimating the usage from the progress failed")
        externalUsage = next(
            (
                usage
                for usage in (moonrakerUsage, sdPositionUsage, progressUsage)
                if usage is not None
            ),
            None,
        )
        usedSince = None
        if self._usageCountedSince is not None:
            usedSince = datetime.fromtimestamp(self._usageCountedSince)
        # per-tool snapshot for api_getLastPrintJobUsage(), taken here because it's the
        # last point where the odometer still holds this job's data -
        # reset_extruded_length() below wipes it, and a second plugin's PRINT_DONE handler
        # may run before or after ours with no defined order
        toolSnapshots = []
        selectedSpools = self.loadSelectedSpools()
        # which tools the job is sliced for - only needed to tell whether a tool without a
        # spool took part, and only when neither the odometer nor Klipper's split can say
        jobSlicedLengths = []
        if (
            printStatus in ("success", "failed", "canceled")
            and externalUsage is None
            and any(spoolModel is None for spoolModel in selectedSpools)
        ):
            try:
                jobSlicedLengths = self._slicedLengthsPerTool(
                    *self._printJobFileLocation()
                )
            except Exception:
                self._logger.debug(
                    "Could not read the job's sliced usage per tool", exc_info=True
                )
        isEverythingBooked = True
        for toolIndex, spoolModel in enumerate(selectedSpools):
            isReadable = spoolModel is not None
            if not isReadable:
                spoolModel = self._lastKnownSpoolOfTool(toolIndex)
            if spoolModel is None:
                self._logToolWithoutSpool(toolIndex, externalUsage, jobSlicedLengths)
                toolSnapshots.append(None)
                continue

            try:
                allExtrusions = self.myFilamentOdometer.getExtrusionAmount()
                currentExtrusionLength = allExtrusions[toolIndex]
            except (KeyError, IndexError):
                currentExtrusionLength = None

            usageSource = "odometer"
            if (
                currentExtrusionLength is None or currentExtrusionLength <= 0.0
            ) and externalUsage is not None:
                # counted by Klipper, or read off the SD file position - a tool the job
                # does not use keeps its odometer value, and the sliced fallback below
                # stays out of it
                externalLength = externalUsage[1].get(toolIndex)
                if externalLength is not None:
                    currentExtrusionLength = externalLength
                    usageSource = externalUsage[2]
            elif (
                (currentExtrusionLength is None or currentExtrusionLength <= 0.0)
                and printStatus == "success"
                and not self._slicedUsageAlreadyBooked
                and slicedUsagePlausible
            ):
                # nothing streamed through octoprint (e.g. printer-storage prints via a
                # connector plugin), so book the sliced filament usage instead
                if not slicedLengthsRead:
                    self._readingFilamentMetaData()
                    slicedLengthsRead = True
                slicedLength = (
                    self.metaDataFilamentLengths[toolIndex]
                    if toolIndex < len(self.metaDataFilamentLengths)
                    else None
                )
                if slicedLength is not None and slicedLength > 0.0:
                    currentExtrusionLength = slicedLength
                    slicedUsageBooked = True
                    usageSource = "slicedMetaData"
                    self._logger.info(
                        "Tool %d: no extrusion tracked by odometer, using sliced "
                        "filament usage of %.1fmm instead" % (toolIndex, slicedLength)
                    )

            if usageSource != "odometer":
                # It is that of the whole print, so a part of it may be booked: when the
                # connection was lost.
                currentExtrusionLength = max(
                    0.0,
                    currentExtrusionLength
                    - self._interruptedPrint.bookedLength(toolIndex),
                )
                uncountedLengths[toolIndex] = currentExtrusionLength

            if currentExtrusionLength is None:
                self._logger.info("Tool %d: No filament extruded" % toolIndex)
                toolSnapshots.append(None)
                continue
            self._logger.info(
                "Tool %d: Extruded filament length: %s"
                % (toolIndex, str(currentExtrusionLength))
            )
            toolSnapshot = self._addUsageToSpool(
                spoolModel,
                toolIndex,
                currentExtrusionLength,
                usageSource,
                usedSince,
                datetime.now(),
            )
            isBooked = (
                isReadable
                and self._databaseManager.saveSpool(
                    spoolModel, suppressConflictMessage=True
                )
                is not None
            )
            if not isBooked and currentExtrusionLength > 0.0:
                self._keepUsageForLater(spoolModel, toolSnapshot, usedSince)
                isEverythingBooked = False
            if not isReadable and spoolModel.created is None:
                # never read since the start, so there is nothing to tell about it
                toolSnapshots.append(None)
                continue
            toolSnapshots.append(toolSnapshot)
            self._recordJobUsage(toolSnapshot)

            # the usage values are carried in the event as well, so a consumer does not
            # have to poll api_getLastPrintJobUsage() - that snapshot is only written
            # after this loop, and another plugin's PRINT_DONE handler may read it before
            # we get there. printStatus is None when this commit comes from a mid-print
            # spool change (selectSpool with commitCurrentSpoolValues) rather than from
            # the end of a job.
            eventPayload = {
                "toolId": toolIndex,
                "databaseId": spoolModel.databaseId,
                "spoolName": spoolModel.displayName,
                "material": spoolModel.material,
                "colorName": spoolModel.colorName,
                "remainingWeight": spoolModel.remainingWeight,
                "usedLength": toolSnapshot["usedLength"],
                "usedWeight": toolSnapshot["usedWeight"],
                "usedCost": toolSnapshot["usedCost"],
                "source": toolSnapshot["source"],
                "printStatus": printStatus,
            }
            self._sendPayload2EventBus(
                EventBusKeys.EVENT_BUS_SPOOL_WEIGHT_UPDATED_AFTER_PRINT, eventPayload
            )

            reload = reload or isBooked

        if moonrakerUsage is not None:
            self._moonrakerUsageBooked = max(
                self._moonrakerUsageBooked, moonrakerUsage[0]
            )
        if sdPositionUsage is not None:
            self._sdPositionUsageBooked = True
        if progressUsage is not None:
            self._progressUsageBooked = True

        bookedSomething = any(
            toolSnapshot is not None and (toolSnapshot["usedLength"] or 0.0) > 0.0
            for toolSnapshot in toolSnapshots
        )
        if printStatus in ("success", "failed", "canceled") and (
            bookedSomething or not self._printJobUsageReported
        ):
            # the whole job, not just this commit - see _recordJobUsage()
            reportTools = self._jobUsageReportTools(toolSnapshots)
            usedSources = {tool["source"] for tool in reportTools if tool is not None}
            if len(usedSources) == 0:
                overallSource = "odometer"
            elif len(usedSources) == 1:
                overallSource = next(iter(usedSources))
            else:
                overallSource = "mixed"

            self._lastPrintJobUsage = {
                "apiVersion": 1,
                "capturedAt": datetime.now().isoformat(),
                "printStatus": printStatus,
                "source": overallSource,
                "currencySymbol": self._settings.get(
                    [SettingsKeys.SETTINGS_KEY_CURRENCY_SYMBOL]
                ),
                "tools": reportTools,
                "job": self._printJobIdentity(),
            }
            # One report per job end, sent once the snapshot exists - also when nothing
            # was booked. A consumer can wait for it instead of reading
            # api_getLastPrintJobUsage() from its own end-of-job handler, which OctoPrint
            # may well run before this one.
            self._sendPayload2EventBus(
                EventBusKeys.EVENT_BUS_PRINT_JOB_USAGE_BOOKED,
                copy.deepcopy(self._lastPrintJobUsage),
            )
            self._printJobUsageReported = True
        elif printStatus in ("success", "failed", "canceled"):
            self._logger.info(
                "end of this job reported again, but nothing new to book - the earlier "
                "report stands"
            )

        if any(length > 0.0 for length in self.myFilamentOdometer.getExtrusionAmount()):
            # Booked, so a spool that is changed now is used from here on, or from where
            # the print goes on after a pause. Where the odometer counts nothing, the end
            # books the job from its start.
            self._usageCountedSince = time.time() if printStatus is None else None

        # the snapshot above must be taken before this reset - it discards the odometer's
        # per-tool data that a second plugin's own PRINT_DONE handler could otherwise race
        # us for
        self.myFilamentOdometer.reset_extruded_length()

        if slicedUsageBooked:
            self._slicedUsageAlreadyBooked = True

        if not isEverythingBooked:
            self._sendMessageToClient(
                "warning",
                N_("Filament not booked yet"),
                N_(
                    "The filament of this print could not be booked on the spool. The "
                    "plugin tries it again every minute."
                ),
            )
        if reload:
            self._sendDataToClient(dict(action="reloadTable and sidebarSpools"))
        return uncountedLengths

    def _lastKnownSpoolOfTool(self, toolIndex):
        # The spool selected for a tool, for when it could not be read just now. None if
        # there is none, or the database does not have it any more.
        databaseIds = self._settings.get(
            [SettingsKeys.SETTINGS_KEY_SELECTED_SPOOLS_DATABASE_IDS]
        )
        databaseId = databaseIds[toolIndex] if toolIndex < len(databaseIds) else None
        if databaseId is None:
            return None
        return self._databaseManager.lastKnownSpool(databaseId)

    def _addUsageToSpool(
        self, spoolModel, toolIndex, usedLength, usageSource, usedSince, usedAt
    ):
        # Adds filament to what the spool has used, from usedSince (None if unknown) to
        # usedAt. Returns it as the snapshot of the tool for the job's usage.
        if usedLength > 0.0:
            if StringUtils.isEmpty(spoolModel.firstUse):
                spoolModel.firstUse = usedSince or usedAt
            if (
                not isinstance(spoolModel.lastUse, datetime)
                or spoolModel.lastUse < usedAt
            ):
                spoolModel.lastUse = usedAt
        # - Used length
        spoolUsedLength = (
            0.0 if StringUtils.isEmpty(spoolModel.usedLength) else spoolModel.usedLength
        )
        self._logger.info(
            "Tool %d: Current Spool used filament length: %s"
            % (toolIndex, str(spoolUsedLength))
        )
        newUsedLength = spoolUsedLength + usedLength
        self._logger.info(
            "Tool %d: New Spool used filament length: %s"
            % (toolIndex, str(newUsedLength))
        )
        spoolModel.usedLength = newUsedLength
        # - Used weight
        diameter = spoolModel.diameter
        density = spoolModel.density
        usedWeight = None
        if diameter is None or density is None:
            self._logger.warning(
                "Tool %d: Could not update spool weight, because diameter or density "
                "not set in spool '%s'" % (toolIndex, spoolModel.displayName)
            )
        else:
            usedWeight = self._calculateWeight(usedLength, diameter, density)
            spoolUsedWeight = (
                0.0 if spoolModel.usedWeight is None else spoolModel.usedWeight
            )
            newUsedWeight = spoolUsedWeight + usedWeight
            spoolModel.usedWeight = newUsedWeight
            self._logger.info(
                "Tool %d: spoolUsedWeight: %s" % (toolIndex, str(spoolUsedWeight))
            )
            self._logger.info(
                "Tool %d: New spoolUsedWeight: %s" % (toolIndex, str(newUsedWeight))
            )
            if spoolModel.totalWeight is not None:
                # saveSpool() does this as well, but not every spool gets there
                spoolModel.remainingWeight = Transformer.calculateRemainingWeight(
                    newUsedWeight, spoolModel.totalWeight
                )

        usedCost = None
        if (
            usedWeight is not None
            and spoolModel.cost is not None
            and spoolModel.totalWeight is not None
            and spoolModel.totalWeight > 0.0
        ):
            usedCost = spoolModel.cost / spoolModel.totalWeight * usedWeight

        return {
            "toolIndex": toolIndex,
            "databaseId": spoolModel.databaseId,
            "spoolName": spoolModel.displayName,
            "vendor": spoolModel.vendor,
            "material": spoolModel.material,
            "diameter": diameter,
            "density": density,
            "usedLength": usedLength,
            "usedWeight": usedWeight,
            "usedCost": usedCost,
            "source": usageSource,
        }

    def _keepUsageForLater(self, spoolModel, toolSnapshot, usedSince):
        self._logger.warning(
            "Tool %d: the usage could not be booked, trying again every minute"
            % toolSnapshot["toolIndex"]
        )
        self._pendingUsage.add(
            {
                "databaseId": spoolModel.databaseId,
                "created": spoolModel.created and str(spoolModel.created),
                "database": self._databaseManager.activeDatabaseAddress(),
                "toolIndex": toolSnapshot["toolIndex"],
                "usedLength": toolSnapshot["usedLength"],
                "source": toolSnapshot["source"],
                "usedSince": usedSince and usedSince.isoformat(),
                "usedAt": datetime.now().isoformat(),
            }
        )

    def _bookPendingUsage(self, usage):
        # Books what _keepUsageForLater() has kept; returns whether that is done with.
        # No event tells about it: the print was reported at its end, and the tool may
        # have another spool by now.
        databaseId = usage["databaseId"]
        with self._databaseManager.keepDatabase():
            spoolModel = self._databaseManager.loadSpool(databaseId)
            if spoolModel is None and self._isSpoolUnreadable(databaseId):
                return False
            address = self._databaseManager.activeDatabaseAddress()
            isSameDatabase = usage["database"] == address
            if usage["created"] is None:
                isSameSpool = isSameDatabase
            else:
                # A server may have got another address. The local database does not
                # stand in for it, even if it has the spool: it was copied to the server
                # once.
                isSameSpool = (
                    spoolModel is not None
                    and usage["created"] == str(spoolModel.created)
                    and usage["database"][0] == address[0]
                )
            if spoolModel is None or not isSameSpool:
                if isSameDatabase:
                    self._logger.warning(
                        "Spool %s was deleted, its usage of %.1fmm is not booked"
                        % (databaseId, usage["usedLength"])
                    )
                return isSameDatabase

            self._logger.info(
                "Booking the usage from %s on spool %s" % (usage["usedAt"], databaseId)
            )
            # an earlier version did not keep it
            usedSince = usage.get("usedSince")
            self._addUsageToSpool(
                spoolModel,
                usage["toolIndex"],
                usage["usedLength"],
                usage["source"],
                usedSince and datetime.fromisoformat(usedSince),
                datetime.fromisoformat(usage["usedAt"]),
            )
            if (
                self._databaseManager.saveSpool(spoolModel, suppressConflictMessage=True)
                is None
            ):
                return False
        try:
            self._mqttManager.publishAllStates()
            self._sendDataToClient(dict(action="reloadTable and sidebarSpools"))
        except Exception:
            # it is booked all the same, and must not be booked again
            self._logger.exception("Could not tell about the booked usage")
        return True

    # the details of a spool that a job usage report carries per spool
    JOB_USAGE_SPOOL_FIELDS = (
        "databaseId",
        "spoolName",
        "vendor",
        "material",
        "usedLength",
        "usedWeight",
        "usedCost",
    )

    def _recordJobUsage(self, toolSnapshot):
        # Keeps one booking of the current job for the job's report. A 0mm booking adds
        # nothing and is left out, so a pause on a printer whose odometer counts nothing
        # (connector printers) neither lists a spool nor turns the source into "mixed".
        if not toolSnapshot["usedLength"]:
            return
        self._printJobUsagePerTool.setdefault(toolSnapshot["toolIndex"], []).append(
            dict(toolSnapshot)
        )

    def _jobUsageReportTools(self, toolSnapshots):
        # The per-tool entries of a job usage report: what the whole job booked on each
        # tool, not just its end. One entry per tool index - a consumer keys them by tool
        # - and None for a tool that booked nothing and has no spool.
        toolCount = max(
            [len(toolSnapshots)]
            + [toolIndex + 1 for toolIndex in self._printJobUsagePerTool]
        )
        tools = []
        for toolIndex in range(toolCount):
            bookings = self._printJobUsagePerTool.get(toolIndex)
            if not bookings:
                # nothing went through this tool during the job: report the spool it has
                # now with what the end booked on it, as before
                toolSnapshot = (
                    toolSnapshots[toolIndex] if toolIndex < len(toolSnapshots) else None
                )
                if toolSnapshot is None:
                    tools.append(None)
                    continue
                bookings = [toolSnapshot]

            # the spools behind the bookings, each once, in order of first use
            spools = []
            sources = []
            for booking in bookings:
                spool = next(
                    (s for s in spools if s["databaseId"] == booking["databaseId"]),
                    None,
                )
                if spool is None:
                    spool = {"usedLength": 0.0, "usedWeight": 0.0, "usedCost": 0.0}
                    spools.append(spool)
                # the spool's details as of its latest booking
                for key in ("databaseId", "spoolName", "vendor", "material"):
                    spool[key] = booking[key]
                spool["usedLength"] += booking["usedLength"]
                # unknown stays unknown - a sum missing one of its parts would look
                # complete
                for key in ("usedWeight", "usedCost"):
                    if spool[key] is None or booking[key] is None:
                        spool[key] = None
                    else:
                        spool[key] += booking[key]
                if booking["source"] not in sources:
                    sources.append(booking["source"])

            usedWeights = [spool["usedWeight"] for spool in spools]
            usedCosts = [spool["usedCost"] for spool in spools]
            # the identity is the spool of the last booking: normally the one in the tool
            # at the job's end, but never one inserted afterwards that took nothing
            lastBooking = bookings[-1]
            tools.append(
                {
                    "toolIndex": toolIndex,
                    "databaseId": lastBooking["databaseId"],
                    "spoolName": lastBooking["spoolName"],
                    "vendor": lastBooking["vendor"],
                    "material": lastBooking["material"],
                    "diameter": lastBooking["diameter"],
                    "density": lastBooking["density"],
                    "usedLength": sum(spool["usedLength"] for spool in spools),
                    "usedWeight": None if None in usedWeights else sum(usedWeights),
                    "usedCost": None if None in usedCosts else sum(usedCosts),
                    "source": sources[0] if len(sources) == 1 else "mixed",
                    "spools": [
                        {key: spool[key] for key in self.JOB_USAGE_SPOOL_FIELDS}
                        for spool in spools
                    ],
                }
            )
        return tools

    def _logShortJobEnd(self, printStatus, printDuration):
        # Said only where the short duration changes what is booked (see
        # commitOdometerData): the sliced fallback is booked for a finished job only,
        # Klipper's own count for any job end on a Moonraker printer. A pause, or a cancel
        # elsewhere, books what it always books - "finished" was simply wrong there.
        if printStatus == "success":
            self._logger.info(
                "print 'finished' after only %.1fs - sliced filament usage will not be "
                "booked (spurious event?)" % printDuration
            )
        elif printStatus in ("failed", "canceled") and self._isMoonrakerConnection():
            self._logger.info(
                "print %s after only %.1fs - Klipper's filament count will not be booked"
                % (printStatus, printDuration)
            )

    def _isMoonrakerConnection(self):
        u1RfidManager = getattr(self, "_u1RfidManager", None)
        return (
            u1RfidManager is not None and u1RfidManager._getConnectorParams() is not None
        )

    #### print job finished
    def _on_printJobFinished(self, printStatus, payload):
        printDuration = payload.get("time") if payload else None
        startedAt = self._interruptedPrint.startedAt or self._printJobStartedTimestamp
        if startedAt is not None:
            # Our own clock where it knows better: some connectors (bambu) always report
            # time=0.0, and OctoPrint starts counting again when it takes a late SD status
            # report of a paused printer for a print started there.
            ownDuration = time.time() - startedAt
            printDuration = max(printDuration or 0.0, ownDuration)
        isEndOfPrint = printStatus != "paused"
        if self._endedBeforePrinting():
            self._logger.info(
                "print %s before the printer printed - only counted filament is booked"
                % printStatus
            )
            printDuration = 0.0
            isEndOfPrint = False
        elif (
            printDuration is not None
            and printDuration < self.MINIMUM_PRINT_DURATION_FOR_SLICED_USAGE
        ):
            self._logShortJobEnd(printStatus, printDuration)
        self._printJobEndFilePosition = self._jobEndFilePosition(payload)
        self._printJobEndProgress = self._jobEndProgress(payload)
        uncountedLengths = self.commitOdometerData(
            printStatus=printStatus, printDuration=printDuration
        )
        if _mayBeReportedAgain(payload):
            self._interruptedPrint.keep(
                self._printJobFileLocation()[1],
                self._printJobEndProgress,
                startedAt,
                uncountedLengths,
            )
        elif isEndOfPrint:
            self._interruptedPrint.forget()

        # update remaining data in selected spools after a print
        selectedSpools = self.loadSelectedSpools()
        requiredWeightResult = self._evaluateRequiredWeight(selectedSpools, None, False)
        requiredWeightResult["action"] = "requiredFilamentChanged"
        self._sendDataToClient(requiredWeightResult)

        if "paused" != printStatus:
            self.clear_temp_offsets()

    def _on_clientOpened(self, payload):
        # Sent right away: OctoPrint keeps messages back until the socket has logged in,
        # and the browser until its own login is done (OctoPrint issue 3400, fixed in
        # 1.4.0).
        selectedSpoolsAsDicts = []

        # sends a popup with the reason itself when the database cannot be reached
        connectionErrorResult = self._databaseManager.testDatabaseConnection()

        # Send plugin storage information
        ## Storage
        if connectionErrorResult is None:
            selectedSpoolsAsDicts = [
                (
                    None
                    if selectedSpool is None
                    else Transformer.transformSpoolModelToDict(selectedSpool)
                )
                for selectedSpool in self.loadSelectedSpools()
            ]

        pluginNotWorking = connectionErrorResult is not None
        self._sendDataToClient(
            dict(
                action="initialData",
                selectedSpools=selectedSpoolsAsDicts,
                isFilamentManagerPluginAvailable=self._filamentManagerPluginImplementation
                is not None,
                pluginNotWorking=pluginNotWorking,
                # the settings keep their buttons as long as anything is migratable; the
                # banner listens to legacyMigrationPending instead
                legacyMigrationAvailable=self._isLegacyMigrationAvailable(),
                legacyMigrationPending=(
                    self._isLegacyMigrationAvailable()
                    and not self._isLegacyMigrationDone()
                    and not self._settings.get_boolean(
                        [SettingsKeys.SETTINGS_KEY_LEGACY_MIGRATION_DISMISSED]
                    )
                ),
                legacyDatabaseUndoAvailable=self._isLegacyMigrationUndoAvailable(
                    "database"
                ),
                legacySettingsUndoAvailable=self._isLegacyMigrationUndoAvailable(
                    "settings"
                ),
                legacySettingsAvailable=self._hasLegacySettings(),
            )
        )
        # data for the sidebar
        self.checkRemainingFilament(shouldWarn=False)
        pass

    def _on_file_selectionChanged(self, payload):
        self.checkRemainingFilament()

    pass

    ############################################################ PUBLIC IMPLEMENTATION API
    def api_getSelectedSpoolInformations(self):
        """
        Returns the current extruded filament for each tool
        :return: array of spoolData-object ....
        """
        spoolModels = self.loadSelectedSpools()
        result = []
        toolIndex = 0
        while toolIndex < len(spoolModels):
            spoolModel = spoolModels[toolIndex]
            spoolData = None
            if spoolModel is not None:
                spoolData = {
                    "toolIndex": toolIndex,
                    "databaseId": spoolModel.databaseId,
                    "spoolName": spoolModel.displayName,
                    "vendor": spoolModel.vendor,
                    "material": spoolModel.material,
                    "diameter": spoolModel.diameter,
                    "density": spoolModel.density,
                    "colorName": spoolModel.colorName,
                    "color": spoolModel.color,
                    "cost": spoolModel.cost,
                    "weight": spoolModel.totalWeight,
                }
            result.append(spoolData)

            toolIndex += 1
        return result

    def api_getExtrusionAmount(self):
        """
        Returns the current extruded filament for each tool
        :return: array of ....
        """
        return self.myFilamentOdometer.getExtrusionAmount()
        pass

    def api_getLastPrintJobUsage(self):
        """
        Returns a per-tool filament usage/cost snapshot of the most recently booked print
        job (success, failed or canceled - never a pause), taken inside
        commitOdometerData() before the odometer reset. Covers both odometer-tracked and
        sliced-metadata-fallback usage, so external consumers don't lose usage to either
        the odometer reset race or the fallback being invisible on
        api_getExtrusionAmount(). Returns None if no print has been booked yet in this
        session.

        Each tool's usage is the whole job's: what pauses and mid-print spool changes
        booked along the way is included. tools[i]["spools"] lists the spools behind
        that sum in order of first use, each once; the identity fields of tools[i]
        describe the spool used last.
        :return: dict, or None
        """
        return self._lastPrintJobUsage

    def api_getJobFilamentUsage(self, origin=None, path=None):
        """
        The sliced filament usage per tool of a job file, by the printer's physical tools,
        shaped like OctoPrint's analysis["filament"]:
        {"tool3": {"length": 42117.06, "volume": 101.2}}. Tools the job does not use are
        absent. Without arguments: the current job - or, once the printer has cleared it,
        the job started last.

        It differs from the file's own analysis where that one is wrong: a printer-storage
        job on a Moonraker printer is read per extruder from Moonraker (the connector
        files every job under tool0, see _getFilamentFromMoonraker), and other
        printer-storage files are read from the file on the printer. :return: dict, or
        None when nothing is known
        """
        if origin is None or path is None:
            origin, path = self._printJobFileLocation()
        if origin is None or path is None:
            return None

        plate = 1
        currentJob = getattr(self._printer, "current_job", None)
        currentOrigin, currentPath = self._getCurrentJobFileLocation()
        if (
            currentJob is not None
            and origin == currentOrigin
            and _isSameJobPath(currentPath, path)
        ):
            plate = getattr(currentJob, "plate", 1)

        filament = self._getFilamentMetaData(origin, path, plate=plate)
        if not filament:
            return None
        usage = {}
        for toolName, toolData in filament.items():
            try:
                length = float((toolData or {}).get("length") or 0.0)
            except (TypeError, ValueError, AttributeError):
                continue
            if length > 0.0:
                # a copy: the dict may be one of the metadata caches' entries
                usage[toolName] = dict(toolData)
        return usage or None

    ########################################################### Hooks and public functions

    def on_after_startup(self):
        """Announce the selected spools and start the managers after startup."""
        # check if needed plugins were available
        self._checkForMissingPluginInfos()

        # Announce the spools restored from settings exactly once, so external
        # consumers of spool_selected/spool_deselected learn the current state
        # after a restart without loadSelectedSpools() itself firing on every read.
        for toolIndex, spoolModel in enumerate(self.loadSelectedSpools()):
            # nothing about a spool that cannot be read: it is still selected
            if spoolModel is not None or self._lastKnownSpoolOfTool(toolIndex) is None:
                self._announceSpoolSelectionChange(toolIndex, spoolModel)

        self._pendingUsage.start()

        # U1 RFID: evaluate the detection chain and start the reader if everything lines
        # up. Never blocks startup - an unreachable U1 just leaves the reader idle.
        self._u1RfidManager.initialize()

        # OctoScale: learn the device's firmware version once, so a too-old device is
        # already known before the user opens a dialog and clicks something.
        self._scheduleOctoScaleFirmwareProbe()
        pass

    def _scheduleOctoScaleFirmwareProbe(self):
        # Probes the OctoScale firmware version off the calling thread. Always off-thread:
        # an unreachable device costs OCTOSCALE_TIMEOUT_SECONDS (8s), which must not be
        # added to OctoPrint's startup or to a settings save.
        #
        # Failure is not propagated anywhere - a probe that cannot reach the device leaves
        # the verdict "unknown", which blocks nothing by design (see OctoScaleFirmware).
        if not self._settings.get_boolean([SettingsKeys.SETTINGS_KEY_OCTOSCALE_ENABLED]):
            return
        baseUrl = self._normalizeOctoScaleUrl(
            self._settings.get([SettingsKeys.SETTINGS_KEY_OCTOSCALE_URL])
        )
        if baseUrl is None:
            return

        def probe():
            try:
                self._probeOctoScaleFirmware(baseUrl)
            except Exception as e:
                self._logger.warning("OctoScale: firmware probe failed: " + str(e))

        threading.Thread(
            target=probe, name="SpoolManager-OctoScaleFirmware", daemon=True
        ).start()

    def on_shutdown(self):
        """Stop the U1 RFID and MQTT managers and the booking of pending usage."""
        pendingUsage = getattr(self, "_pendingUsage", None)
        if pendingUsage is not None:
            pendingUsage.shutdown()
        u1RfidManager = getattr(self, "_u1RfidManager", None)
        if u1RfidManager is not None:
            u1RfidManager.shutdown()
        mqttManager = getattr(self, "_mqttManager", None)
        if mqttManager is not None:
            mqttManager.shutdown()

    def get_sorting_key(self, context=None):
        """Shut down before OctoPrint-MQTT, so the offline status still goes out."""
        # Before OctoPrint-MQTT disconnects, so the offline status still goes out.
        if context == "ShutdownPlugin.on_shutdown":
            return 1
        return None

    def on_filePreprocessor(
        self,
        path,
        file_object,
        links=None,
        printer_profile=None,
        allow_overwrite=True,
        *args,
        **kwargs,
    ):
        """File preprocessor hook: analyse uploads to the printer for filament use.

        Returns:
            The file object, wrapped for the analysis where applicable.
        """
        # Every upload passes through here, whatever storage it goes to. A copy is only
        # taken while the connected printer's storage takes files but cannot hand them
        # back (the serial connector declares read_file=False for an SD card) - where it
        # can, _getFilamentFromPrinterFile() reads the file from the printer itself.
        try:
            if not self._printerStorageCannotBeReadBack():
                return file_object
            if not octoprint.filemanager.valid_file_type(path, type="gcode"):
                return file_object
            return self._printerUploadAnalysis.wrapUpload(path, file_object)
        except Exception:
            self._logger.exception("Could not take a copy of the upload '%s'" % path)
            return file_object

    def _printerStorageCannotBeReadBack(self):
        capabilities = _storageCapabilitiesOf(getattr(self._printer, "_connection", None))
        return (
            capabilities is not None
            and bool(getattr(capabilities, "write_file", False))
            and not getattr(capabilities, "read_file", False)
        )

    # OctoPrint's tag on the commands that start a print, ahead of the file's own lines
    PRINT_START_TAG = "trigger:comm.start_print"
    # and on those lines, which a print from the printer's SD card does not have
    FILE_LINE_TAG = "source:file"

    def _countFromFirstLine(self):
        """
        Starts the count with the print itself. PRINT_STARTED is handled while the file's
        first lines are already being sent, too late for the modes and the tool they set.
        """
        self._isStreamedPrint = False
        if self._countedPrint == "reported":
            # the event was faster, or the print before is not booked yet: its count stays
            self.myFilamentOdometer.start_file()
        else:
            self._countedPrint = "sent"
            self.myFilamentOdometer.reset()

    # Listen to all  g-code which where already sent to the printer (thread:
    # comm.sending_thread)
    def on_sentGCodeHook(
        self, comm_instance, phase, cmd, cmd_type, gcode, *args, **kwargs
    ):
        """G-code sent hook: feed the command to the filament odometer."""

        tags = kwargs.get("tags", ())
        if tags is None:
            # The printer asked for this line again, and it was counted when it was sent
            # first. Only such a line has no tags, any other one has at least an empty
            # set.
            return
        # Counted right here and not through a queue: a line takes about a microsecond,
        # and what is booked at the end of a print, on a pause or on a spool change has
        # to hold every line sent so far.
        if self.PRINT_START_TAG in tags:
            self._countFromFirstLine()
        elif self.FILE_LINE_TAG in tags:
            self._isStreamedPrint = True
        self.myFilamentOdometer.processGCodeLine(cmd)

    # Listen to what the printer answers (thread: comm.monitoring_thread). Only the SD
    # status report is of interest, so the check is a cheap substring test.
    SD_STATUS_REPORT = re.compile(
        r"SD printing byte (?P<current>[0-9]+)/(?P<total>[0-9]+)"
    )

    def on_receivedGCodeHook(self, comm_instance, line, *args, **kwargs):
        """G-code received hook: track the SD print progress from status reports.

        Returns:
            The unchanged line.
        """
        if "SD printing byte" in line:
            match = self.SD_STATUS_REPORT.search(line)
            if match:
                current = int(match.group("current"))
                total = int(match.group("total"))
                if current > 0 or total > 0:
                    # "0/0" is Marlin for "not printing", not a position
                    self._lastSdStatusReport = (current, total)
        return line

    def on_event(self, event, payload):
        """Track prints, clients and files from OctoPrint events."""

        # if (event != "RegisteredMessageReceived"):
        #   print("*** EVENT: " + event)
        #
        # if ("plugin_spoolmanager" in event):
        #   print(payload)
        #   pass

        if Events.CLIENT_OPENED == event:
            self._on_clientOpened(payload)
            return

        # The U1 reader derives its host from the active printer connection, so a
        # connect/disconnect has to re-run the detection chain - otherwise it would keep
        # talking to the previously connected printer.
        if event in (Events.CONNECTED, Events.DISCONNECTED):
            u1RfidManager = getattr(self, "_u1RfidManager", None)
            if u1RfidManager is not None:
                u1RfidManager.refresh()

        elif Events.PRINTER_STATE_CHANGED == event:
            self._notePrinterState((payload or {}).get("state_id"))

        elif Events.PRINT_STARTED == event:
            if self._isRunningPrintJobStartedAgain():
                self._logger.info("The running print was reported as started again")
            else:
                self._beginPrintJob(payload or {})

        elif Events.PRINT_PAUSED == event:
            self._on_printJobFinished("paused", payload)

        elif Events.PRINT_DONE == event:
            self._printJobRunning = False
            self._on_printJobFinished("success", payload)

        elif Events.PRINT_FAILED == event:
            self._printJobRunning = False
            if not self.alreadyCanceled:
                self._on_printJobFinished("failed", payload)

        elif Events.PRINT_CANCELLED == event:
            self._printJobRunning = False
            self.alreadyCanceled = True
            self._on_printJobFinished("canceled", payload)

        if event in (Events.PRINT_DONE, Events.PRINT_FAILED, Events.PRINT_CANCELLED):
            self._countedPrint = None

        if Events.SETTINGS_UPDATED == event:
            self._applyG90Setting()

        if event in (Events.FILE_ADDED, Events.FILE_REMOVED, Events.TRANSFER_FAILED):
            printerUploadAnalysis = getattr(self, "_printerUploadAnalysis", None)
            if printerUploadAnalysis is not None and payload:
                if Events.FILE_ADDED == event:
                    printerUploadAnalysis.onFileAdded(
                        payload.get("storage"), payload.get("path")
                    )
                elif Events.FILE_REMOVED == event:
                    printerUploadAnalysis.onFileRemoved(
                        payload.get("storage"), payload.get("path")
                    )
                else:
                    # "remote" is the file's path on the printer, as in FILE_ADDED
                    printerUploadAnalysis.onTransferFailed(payload.get("remote"))

        if Events.FILE_SELECTED == event:
            self._noteSelectedFile(payload or {})

        if (
            Events.FILE_SELECTED == event
            or Events.FILE_DESELECTED == event
            or Events.METADATA_ANALYSIS_FINISHED == event
            or Events.UPDATED_FILES == event
        ):
            self._on_file_selectionChanged(payload)
            return

        pass

    def get_settings_restricted_paths(self):
        """Restrict the database password and the tag keys in the settings to admins."""
        # Settings that must not be handed to clients without admin rights. OctoPrint
        # keeps these out of the settings payload it serves, so an anonymous or read-only
        # session cannot read them back out of the browser.
        #
        # Both entries are credentials the user supplied, not plugin data: the database
        # password, and the manufacturer keys for reading protected vendor tags. Neither
        # is needed to render anything - the settings dialog shows a status ("set" / "not
        # set" / "does not match") rather than the value itself.
        #
        # This hook did not exist in this plugin before; the database password was public
        # to any logged-in client. Adding the tag keys was the occasion to close that too.
        return {
            "admin": [
                [SettingsKeys.SETTINGS_KEY_DATABASE_PASSWORD],
                [SettingsKeys.SETTINGS_KEY_OCTOSCALE_TAG_KEYS],
            ]
        }

    def on_settings_save(self, data):
        """Save the settings and apply changed offsets, database and MQTT settings."""
        # Enable cleaning up any offsets that are turned off
        oldToolOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_TOOL_OFFSET_ENABLED]
        )
        oldBedOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_BED_OFFSET_ENABLED]
        )
        oldEnclosureOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_ENCLOSURE_OFFSET_ENABLED]
        )

        # capture the old OctoScale identity, so a cached firmware verdict cannot outlive
        # the device it was measured on
        oldOctoScaleIdentity = (
            self._settings.get_boolean([SettingsKeys.SETTINGS_KEY_OCTOSCALE_ENABLED]),
            self._normalizeOctoScaleUrl(
                self._settings.get([SettingsKeys.SETTINGS_KEY_OCTOSCALE_URL])
            ),
        )

        # # default save function
        octoprint.plugin.SettingsPlugin.on_settings_save(self, data)

        newOctoScaleIdentity = (
            self._settings.get_boolean([SettingsKeys.SETTINGS_KEY_OCTOSCALE_ENABLED]),
            self._normalizeOctoScaleUrl(
                self._settings.get([SettingsKeys.SETTINGS_KEY_OCTOSCALE_URL])
            ),
        )
        if oldOctoScaleIdentity != newOctoScaleIdentity:
            # Pointing at a different device, or turning the feature on, makes any cached
            # verdict meaningless - drop it and measure the new target.
            self.invalidateOctoScaleFirmwareCache()
            self._scheduleOctoScaleFirmwareProbe()

        # Clean up any offsets that are turned off
        newToolOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_TOOL_OFFSET_ENABLED]
        )
        newBedOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_BED_OFFSET_ENABLED]
        )
        newEnclosureOffsetEnabled = self._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_ENCLOSURE_OFFSET_ENABLED]
        )

        offsetCleanup = False
        offset_dict = dict()
        if not newToolOffsetEnabled and oldToolOffsetEnabled:
            offsetCleanup = True
            offset_dict["tool0"] = 0
        if not newBedOffsetEnabled and oldBedOffsetEnabled:
            offsetCleanup = True
            offset_dict["bed"] = 0
        if not newEnclosureOffsetEnabled and oldEnclosureOffsetEnabled:
            offsetCleanup = True
            offset_dict["chamber"] = 0

        if offsetCleanup:
            self._printer.set_temperature_offset(offset_dict)

        # Update Temperature Offsets
        self.update_temp_offsets()

        # MQTT: the next tick clears what moved or was turned off and publishes again
        self._mqttManager.reconfigure()

        # U1 RFID: enabling/disabling has to start or stop the reader right away
        u1RfidManager = getattr(self, "_u1RfidManager", None)
        if u1RfidManager is not None:
            u1RfidManager.refresh()

        self._applyDatabaseSettings()

    def _applyDatabaseSettings(self):
        # In case we are switching between internal and external storage
        databaseSettings = self._buildDatabaseSettingsFromPluginSettings()
        if not self._databaseManager.isActiveDatabaseReady(databaseSettings):
            self._databaseManager.createMissingTables(databaseSettings)
        self._databaseManager.assignNewDatabaseSettings(databaseSettings)

    # explicitly declare the API protection status, will become the default in a future
    # OctoPrint version
    def is_api_protected(self):
        """Restrict the simple API to logged-in users."""
        return True

    # to allow the frontend to trigger an update
    def on_api_get(self, request):
        """Return the default settings or additional settings values; requires settings
        permission.
        """
        if not Permissions.SETTINGS.can():
            return "Insufficient rights", 403

        if len(request.values) != 0:
            action = request.values["action"]

            if "getDefaultSettings" == action:
                return flask.jsonify(self.get_settings_defaults())

            # because of some race conditions, we can't push the initialDate during
            # client-open event. So we provide the settings on request
            if "additionalSettingsValues" == action:
                return flask.jsonify(
                    {
                        "isFilamentManagerPluginAvailable": (
                            self._filamentManagerPluginImplementation is not None
                        ),
                        "isMqttPluginAvailable": (
                            self._mqttManager.isMqttPluginAvailable()
                        ),
                        "mqttStatus": self._mqttManager.statusInfo(),
                        "mqttInstancePlaceholder": self._mqttManager.instanceName(),
                    }
                )

    ##~~ SettingsPlugin mixin
    def get_settings_defaults(self):
        """Return the default plugin settings."""

        settings = dict(installed_version=self._plugin_version)

        # Not visible
        settings[SettingsKeys.SETTINGS_KEY_SELECTED_SPOOLS_DATABASE_IDS] = []

        ## General
        settings[SettingsKeys.SETTINGS_KEY_REMINDER_SELECTING_SPOOL] = True
        settings[SettingsKeys.SETTINGS_KEY_WARN_IF_SPOOL_NOT_SELECTED] = True
        settings[SettingsKeys.SETTINGS_KEY_WARN_IF_FILAMENT_NOT_ENOUGH] = True
        settings[SettingsKeys.SETTINGS_KEY_CURRENCY_SYMBOL] = "€"
        settings[SettingsKeys.SETTINGS_KEY_SAFETY_LENGTH] = 0
        settings[SettingsKeys.SETTINGS_KEY_LENGTH_UNIT] = "mm"
        settings[SettingsKeys.SETTINGS_KEY_WEIGHT_UNIT] = "g"
        settings[SettingsKeys.SETTINGS_KEY_DEFAULT_VIEW_MODE_SIMPLE] = True

        ## Performance
        settings[SettingsKeys.SETTINGS_KEY_PERFORMANCE_LAZY_LOAD_SPOOL_SELECTOR_DATA] = (
            False
        )
        settings[SettingsKeys.SETTINGS_KEY_PERFORMANCE_LAZY_LOAD_SPOOL_TABLE] = False

        ## QR-Code
        settings[SettingsKeys.SETTINGS_KEY_QR_CODE_ENABLED] = True
        settings[SettingsKeys.SETTINGS_KEY_QR_CODE_USE_URL_PREFIX] = False
        settings[SettingsKeys.SETTINGS_KEY_QR_CODE_URL_PREFIX] = None
        settings[SettingsKeys.SETTINGS_KEY_QR_CODE_FILL_COLOR] = "#008000"
        settings[SettingsKeys.SETTINGS_KEY_QR_CODE_BACKGROUND_COLOR] = "#ffffff"
        settings[SettingsKeys.SETTINGS_KEY_QR_CODE_WIDTH] = "100"
        settings[SettingsKeys.SETTINGS_KEY_QR_CODE_HEIGHT] = "100"
        settings[SettingsKeys.SETTINGS_KEY_QR_CODE_LABEL_WIDTH_MM] = "89"
        settings[SettingsKeys.SETTINGS_KEY_QR_CODE_LABEL_HEIGHT_MM] = "36"

        ## Temperature
        settings[SettingsKeys.SETTINGS_KEY_TOOL_OFFSET_ENABLED] = False
        settings[SettingsKeys.SETTINGS_KEY_BED_OFFSET_ENABLED] = False
        settings[SettingsKeys.SETTINGS_KEY_ENCLOSURE_OFFSET_ENABLED] = False

        ## OctoScale
        settings[SettingsKeys.SETTINGS_KEY_OCTOSCALE_ENABLED] = False
        settings[SettingsKeys.SETTINGS_KEY_OCTOSCALE_URL] = ""
        settings[SettingsKeys.SETTINGS_KEY_OCTOSCALE_NFCV_FORMAT] = "extended"
        # Extended by default here too, matching NFC-V above: it is the only format that
        # carries every field (drying values, TD, multi-color, transparent/rainbow), so
        # the tag round-trips a spool without silently dropping data. Two consequences
        # worth knowing:
        #  - This only affects FRESH installs. An existing instance keeps whatever it has
        #    stored; a default never rewrites a saved setting.
        #  - NTAG213 cannot do Extended - the firmware rejects such a write outright
        #    rather than falling back (see TagFormats.py's TAG_FORMAT_NTAG_EXTENDED).
        #    Anyone using NTAG213 has to switch this to OpenSpool by hand.
        settings[SettingsKeys.SETTINGS_KEY_OCTOSCALE_NTAG_FORMAT] = "extended"
        settings[SettingsKeys.SETTINGS_KEY_OCTOSCALE_TAG_READING_ENABLED] = False
        settings[SettingsKeys.SETTINGS_KEY_OCTOSCALE_VENDOR_TAG_WRITE_ENABLED] = False
        # Empty on purpose: no manufacturer key material ships with this plugin, and the
        # parsers that need one disable themselves until the user supplies it.
        settings[SettingsKeys.SETTINGS_KEY_OCTOSCALE_TAG_KEYS] = {}

        ## SpoolmanDB-Community
        ## Optional spool fields
        settings[SettingsKeys.SETTINGS_KEY_TD_FIELD_ENABLED] = False

        ## SpoolmanDB-Community
        settings[SettingsKeys.SETTINGS_KEY_SPOOLMANDB_ENABLED] = False
        settings[SettingsKeys.SETTINGS_KEY_SPOOLMANDB_CACHE_TTL_DAYS] = 7

        ## TigerTag id lookup tables (auto-update from TigerTag-SDK-Python)
        # Enabled by default, unlike SpoolmanDB: these tables aren't an optional
        # convenience, they're what TigerTag reading/writing needs to resolve anything
        # beyond the sparse offline fallback snapshot.
        settings[SettingsKeys.SETTINGS_KEY_TIGERTAG_IDS_AUTO_UPDATE_ENABLED] = True

        ## Debugging
        settings[SettingsKeys.SETTINGS_KEY_SQL_LOGGING_ENABLED] = False
        settings[SettingsKeys.SETTINGS_KEY_EXTRUSION_DEBUGGING_ENABLED] = False

        ## MQTT (read-only publishing via the OctoPrint-MQTT plugin)
        # U1 RFID: off by default - without an explicit opt-in no websocket is opened
        settings[SettingsKeys.SETTINGS_KEY_U1RFID_ENABLED] = False

        settings[SettingsKeys.SETTINGS_KEY_MQTT_ENABLED] = False
        settings[SettingsKeys.SETTINGS_KEY_MQTT_DISCOVERY_ENABLED] = True
        settings[SettingsKeys.SETTINGS_KEY_MQTT_DISCOVERY_PREFIX] = "homeassistant"
        settings[SettingsKeys.SETTINGS_KEY_MQTT_TOPIC_BASE] = (
            "octoprint/plugin/SpoolManagerExtended"
        )
        # Empty here, because this runs before self._settings is injected; the first start
        # stores the instance title (host name without one), see MqttManager.
        settings[SettingsKeys.SETTINGS_KEY_MQTT_INSTANCE_NAME] = ""
        settings[SettingsKeys.SETTINGS_KEY_MQTT_RETAIN] = True
        settings[SettingsKeys.SETTINGS_KEY_MQTT_APPEND_INSTANCE] = True
        settings[SettingsKeys.SETTINGS_KEY_MQTT_QOS] = 0
        # Minimum seconds between two state messages of a tool; 0 sends every change.
        settings[SettingsKeys.SETTINGS_KEY_MQTT_INTERVAL] = 0
        settings[SettingsKeys.SETTINGS_KEY_LEGACY_MIGRATION_DISMISSED] = False

        ## Database
        ## nested settings are not working, because if only a few attributes are changed
        #    it only returns these few attributes, instead the default values + adjusted
        #    values
        settings[SettingsKeys.SETTINGS_KEY_DATABASE_USE_EXTERNAL] = False
        databaseLocation = DatabaseManager.buildDefaultDatabaseFileLocation(
            self.get_plugin_data_folder()
        )
        settings[SettingsKeys.SETTINGS_KEY_DATABASE_LOCAL_FILELOCATION] = databaseLocation
        # Type of the external database, the local one is always SQLite.
        settings[SettingsKeys.SETTINGS_KEY_DATABASE_TYPE] = "postgres"
        settings[SettingsKeys.SETTINGS_KEY_DATABASE_HOST] = "localhost"
        settings[SettingsKeys.SETTINGS_KEY_DATABASE_PORT] = 5432
        settings[SettingsKeys.SETTINGS_KEY_DATABASE_NAME] = "SpoolDatabase"
        settings[SettingsKeys.SETTINGS_KEY_DATABASE_USER] = ""
        settings[SettingsKeys.SETTINGS_KEY_DATABASE_PASSWORD] = ""
        # {
        #   "localDatabaseFileLocation": "",
        #   "type": "postgres",
        #   "host": "localhost",
        #   "port": 5432,
        #   "databaseName": "SpoolDatabase",
        #   "user": "Username",
        #   "password": "Example7nEbvTCaXnmnt!39epZbANcPassword"
        # }

        settings["excludedFromTemplateCopy"] = []
        return settings

    ##~~ TemplatePlugin mixin
    def get_template_configs(self):
        """Register the plugin's tab, settings and sidebar templates."""
        # The template files keep their original "SpoolManager_" prefix after the plugin
        # was renamed to SpoolManagerExtended, so every entry names its template
        # explicitly - otherwise OctoPrint derives the filename from the identifier and
        # finds nothing.
        return [
            dict(type="tab", name="Spools", template="SpoolManager_tab.jinja2"),
            dict(
                type="settings",
                custom_bindings=True,
                name="Spool Manager Extended",
                template="SpoolManager_settings.jinja2",
            ),
            dict(
                type="sidebar",
                name="Spools",
                icon="life-ring",
                template="SpoolManager_sidebar.jinja2",
            ),
        ]

    def get_template_vars(self):
        """Expose the plugin version and the columns of the CSV file to the settings."""
        return {
            "version": self._plugin_version,
            "csvColumns": CSVExportImporter.columnList(),
        }

    def bodysize_hook(self, current_max_body_sizes, *args, **kwargs):
        """Allow imports of up to 100 MB; OctoPrint's limit is 100 KB."""
        return [
            ("POST", route, 100 * 1024 * 1024)
            for route in ("/importCSV", "/importDatabaseDump", "/importDatabaseFile")
        ]

    def is_template_autoescaped(self):
        """Enable autoescaping for the plugin's templates."""
        # Without this OctoPrint wraps the templates in "autoesc false" and logs a warning
        # on every start; OctoPrint 2.1 enforces autoescaping anyway. The templates output
        # only _() strings (Markup under autoescape), macros, element ids and url_for()
        # URLs.
        return True

    ##~~ AssetPlugin mixin
    def get_assets(self):
        """Return the plugin's JavaScript and CSS assets."""
        # Define your plugin's asset files to automatically include in the
        # core UI here.
        return dict(
            js=[
                "js/quill.min.js",
                # Minified 3rd-party assets adopted from mdziekon/OctoPrint-SpoolManager
                # PR #13 (GH-12)
                "js/tinycolor.min.js",
                # Shared constants/helpers, adopted from mdziekon/OctoPrint-SpoolManager
                # PR #11 (GH-10). Load order matters: constants -> utils -> dialogs ->
                # ComponentFactory -> SpoolItem -> consumers
                "js/common/constants.js",
                "js/common/utils.js",
                "js/common/colorPicker.js",
                "js/common/dialogs.js",
                "js/ResetSettingsUtilV3.js",
                "js/ComponentFactory.js",
                "js/TableItemHelper.js",
                "js/SpoolManager-SpoolItem.js",
                # Shared MQTT settings tab, used by SpoolManager.js
                "js/SpoolManager-mqtt.js",
                # Shared Export / Import tab
                "js/SpoolManager-transfer.js",
                "js/SpoolManager-BrowserSettings.js",
                "js/SpoolManager.js",
                "js/SpoolManager-APIClient.js",
                "js/SpoolManager-SpoolSelectionTableComp.js",
                "js/SpoolManager-OctoScale.js",
                "js/SpoolManager-EditSpoolDialog.js",
                "js/SpoolManager-AddSpoolWizard.js",
                "js/SpoolManager-ImportDialog.js",
                "js/settings_help.js",
            ],
            css=[
                "css/quill.snow.css",
                "css/SpoolManager.css",
                "css/settings_help.css",
            ],
        )

    ##~~ Softwareupdate hook
    def get_update_information(self):
        """Provide the softwareupdate check configuration for this plugin."""
        # Define the configuration for your plugin to use with the Software Update Plugin
        # here. See
        # https://docs.octoprint.org/en/master/bundledplugins/softwareupdate.html for
        # details.
        return dict(
            SpoolManagerExtended=dict(
                displayName="SpoolManagerExtended Plugin",
                displayVersion=self._plugin_version,
                # version check: GitHub repository
                type="github_release",
                user="Ajimaru",
                repo="OctoPrint-SpoolManagerExtended",
                current=self._plugin_version,
                # Pre-releases are offered only on the pre-release channel; its key must
                # differ from the stable branch, or OctoPrint treats the channel as
                # stable.
                stable_branch=dict(name="Stable", branch="main", commitish=["main"]),
                prerelease_branches=[
                    dict(
                        name="Pre-release",
                        branch="testing",
                        commitish=["main", "testing"],
                    )
                ],
                # update method: pip
                pip="https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/archive/{target_version}.zip",  # noqa: E501
            )
        )

    def register_custom_events(*args, **kwargs):
        """Register the plugin's custom events."""
        return [
            EventBusKeys.EVENT_BUS_SPOOL_WEIGHT_UPDATED_AFTER_PRINT,
            EventBusKeys.EVENT_BUS_PRINT_JOB_USAGE_BOOKED,
            EventBusKeys.EVENT_BUS_SPOOL_WEIGHT_MEASURED,
            EventBusKeys.EVENT_BUS_SPOOL_SELECTED,
            EventBusKeys.EVENT_BUS_SPOOL_DESELECTED,
            EventBusKeys.EVENT_BUS_SPOOL_ADDED,
            EventBusKeys.EVENT_BUS_SPOOL_DELETED,
        ]

    # def message_on_connect(self, comm, script_type, script_name, *args, **kwargs):
    #   print(script_name)
    #   if not script_type == "gcode" or not script_name == "afterPrinterConnected":
    #       return None
    #
    #   prefix = None
    #   postfix = "M117 OctoPrint connected"
    #   variables = dict(myvariable="Hi! I'm a variable!")
    #   return prefix, postfix, variables


# If you want your plugin to be registered within OctoPrint under a different name than
# what you defined in pyproject.toml, you may define that here. Same goes for the other
# metadata derived from pyproject.toml that can be overwritten via
# __plugin_xyz__ control properties. See the documentation for that.
__plugin_name__ = "SpoolManagerExtended Plugin"
# OctoPrint only reads the package metadata's "Author", which pyproject.toml does not set.
__plugin_author__ = "Ajimaru, based on work of OllisGit"
__plugin_pythoncompat__ = ">=3.10,<3.16"

# OctoPrint has no __plugin_octoprintcompat__ control property - only Python compatibility
# is gated automatically. The 1.x branch is not supported, so check the core version here
# instead: __plugin_check__ is called before the plugin is loaded and refuses the load
# when it returns False. Note ">=2.0.0" already accepts 2.0.0 release candidates.
OCTOPRINT_COMPAT = ">=2.0.0"


def __plugin_check__():
    if is_octoprint_compatible(OCTOPRINT_COMPAT):
        return True

    logging.getLogger("octoprint.plugins." + __name__).error(
        "SpoolManagerExtended requires OctoPrint %s, but this is OctoPrint %s. "
        "The plugin will not be loaded. Please update OctoPrint.",
        OCTOPRINT_COMPAT,
        get_octoprint_version_string(),
    )
    return False


def __plugin_load__():
    global __plugin_implementation__
    __plugin_implementation__ = SpoolmanagerPlugin()

    global __plugin_hooks__
    __plugin_hooks__ = {
        "octoprint.plugin.softwareupdate.check_config": (
            __plugin_implementation__.get_update_information
        ),
        "octoprint.comm.protocol.gcode.sent": __plugin_implementation__.on_sentGCodeHook,
        "octoprint.comm.protocol.gcode.received": (
            __plugin_implementation__.on_receivedGCodeHook
        ),
        "octoprint.filemanager.preprocessor": (
            __plugin_implementation__.on_filePreprocessor
        ),
        "octoprint.server.http.bodysize": __plugin_implementation__.bodysize_hook,
        # "octoprint.comm.protocol.scripts": __plugin_implementation__.message_on_connect
        "octoprint.events.register_custom_events": (
            __plugin_implementation__.register_custom_events
        ),
    }
