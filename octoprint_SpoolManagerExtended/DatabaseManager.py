"""Database access of the plugin: local SQLite or external MySQL."""

import contextlib
import copy
import datetime
import json
import logging
import os
import pathlib
import re
import sqlite3
import tempfile
import threading
from time import monotonic

from peewee import (
    DoesNotExist,
    MySQLDatabase,
    OperationalError,
    PostgresqlDatabase,
    SchemaManager,
    SqliteDatabase,
    chunked,
    fn,
    sort_models,
)
from playhouse.shortcuts import ReconnectMixin, model_to_dict

from octoprint_SpoolManagerExtended.api import Transformer
from octoprint_SpoolManagerExtended.common import (
    ErrorMessages,
    FileNames,
    RfidKeyCollision,
    StringUtils,
)
from octoprint_SpoolManagerExtended.common.StringUtils import N_
from octoprint_SpoolManagerExtended.models.PluginMetaDataModel import (
    PluginMetaDataModel,
)
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel
from octoprint_SpoolManagerExtended.WrappedLoggingHandler import WrappedLoggingHandler

# from octoprint_SpoolManagerExtended.models.MaterialModel import MaterialModel
# from octoprint_SpoolManagerExtended.models.MaterialCharacteristicModel import
#     MaterialCharacteristicModel

FORCE_CREATE_TABLES = False

CURRENT_DATABASE_SCHEME_VERSION = 14

# Filename of the local SQLite database inside the plugin's data folder. Fixed, not
# derived from the plugin identifier - the legacy migration relies on that.
DATABASE_FILE_NAME = "spoolmanager.db"

# List all Models
MODELS = [PluginMetaDataModel, SpoolModel]

# Seconds to wait for a connection to a PostgreSQL server; the MySQL driver has the same
# default.
CONNECT_TIMEOUT = 10

# Seconds to wait for a single answer of a MySQL server; the driver of PostgreSQL has no
# such limit.
READ_TIMEOUT = 30

# Seconds a server that did not answer is left alone at most, see _DeadServerMixin.
LONGEST_PAUSE = 30

# Seconds to wait for a database that is only looked at, e.g. by the connection test.
LOOK_CONNECT_TIMEOUT = 5
LOOK_READ_TIMEOUT = 15

# Seconds to wait at most for a booking that is under way: before other database settings
# take effect, see DatabaseManager.keepDatabase(), and at the end of OctoPrint.
LONGEST_BOOKING = 10

# Why the calling thread's last DatabaseManager.saveSpool() returned what it did - see
# getLastSaveOutcome(). saveSpool() itself keeps answering "databaseId or None" for all of
# its callers; these tell a caller that has to explain a None which None it got.
SAVE_OUTCOME_SAVED = "saved"
SAVE_OUTCOME_VERSION_CONFLICT = "versionConflict"
SAVE_OUTCOME_DELETED = "deleted"
SAVE_OUTCOME_DATABASE_ERROR = "databaseError"


class _DeadServerMixin:
    # Leaves a server that did not answer alone for three times as long as it kept the
    # connection waiting. A request needs the database several times, and peewee lets one
    # thread after the other connect: each of them waited for the whole time limit, which
    # took minutes for the table, and 90 seconds until a print could start.
    # A server that refuses at once, such as one that is starting, is asked again at once.
    _pause = (0, ())

    def _connect(self):
        # peewee holds its lock here, so the threads after the first one see the pause
        end, reason = self._pause
        if monotonic() < end:
            raise OperationalError(*reason)
        start = monotonic()
        try:
            return super()._connect()
        except Exception as e:
            now = monotonic()
            self._pause = (now + min(3 * (now - start), LONGEST_PAUSE), e.args)
            raise

    def endPause(self):
        self._pause = (0, ())


class _ExternalPostgresqlDatabase(_DeadServerMixin, PostgresqlDatabase):
    pass


class _ReconnectingMySQLDatabase(_DeadServerMixin, ReconnectMixin, MySQLDatabase):
    # A thread's connection now stays open until that thread closes it, so a pool thread
    # that idles longer than the server's wait_timeout can come back to a connection the
    # server has dropped. ReconnectMixin reopens it on "server has gone away" instead of
    # failing the request - never inside a transaction, where it re-raises.
    pass


def _lowerCase(value):
    return value.lower() if isinstance(value, str) else value


class DatabaseManager:
    """Open the spool database, upgrade its schema and run all spool queries."""

    class DatabaseSettings:
        # Internal stuff
        baseFolder = ""
        fileLocation = ""
        # External stuff
        useExternal = False
        type = "postgresql"  # postgresql,  mysql NOT sqlite
        name = ""
        host = ""
        port = 0
        user = ""
        password = ""

        def __str__(self):
            # mask the password, because this string ends up in octoprint.log
            maskedDict = dict(self.__dict__)
            if maskedDict.get("password"):
                maskedDict["password"] = "*****"
            return str(maskedDict)

    def __init__(self, parentLogger, sqlLoggingEnabled):
        self.sqlLoggingEnabled = sqlLoggingEnabled
        self._logger = logging.getLogger(
            parentLogger.name + "." + self.__class__.__name__
        )
        self._sqlLogger = logging.getLogger(
            parentLogger.name + "." + self.__class__.__name__ + ".SQL"
        )

        # Connection state is per thread, because the connection is: peewee keeps one
        # connection per thread on a database object. A single shared flag let one
        # request's closeDatabase() report "Database not connected" to another request
        # still in the middle of its own work. Created before _isConnected and
        # _currentErrorMessageDict, which are stored in here.
        self._threadState = threading.local()
        # One database object per database the settings point at - see
        # _getOrBuildBoundDatabase(). _databaseSignature says which one it was built for.
        self._database = None
        self._databaseSignature = None
        self._databaseBuildLock = threading.Lock()
        self._importLock = threading.Lock()
        # Held while other settings must not take effect - see keepDatabase()
        self._databaseChangeLock = threading.RLock()
        self._databaseSettings = None
        self._sendDataToClient = None
        self._isConnected = False
        self._currentErrorMessageDict = None
        # True when an external database still has an old scheme (auto-upgrade only runs
        # for local SQLite)
        self._schemeUpgradeNeeded = False
        # Whether the tables of the database in use are known to exist: not after a start
        # or a change of the settings that could not reach it or not create them.
        self._tablesExist = False
        # Whether the first connection to the database in use still has to check that
        self._isCheckPending = False
        # What loadSpool() found last, by id - see lastKnownSpool()
        self._lastKnownSpools = {}

    # Whether the calling thread holds a connection it opened through connectoToDatabase()
    # - see _threadState in __init__. Tests set it directly to hand the manager a
    # connection they opened themselves.
    @property
    def _isConnected(self):
        return getattr(self._threadState, "isConnected", False)

    @_isConnected.setter
    def _isConnected(self, value):
        self._threadState.isConnected = value

    # The connection error of the calling thread's last connect. Every connect and close
    # resets it, and every request connects and closes - with a single shared value,
    # another request cleared or replaced an error between its writer storing it and
    # reading it back (connection test, dump export/import, scheme upgrade).
    # Every reader runs in the thread that stored the error, so nothing needs to see
    # another thread's value.
    @property
    def _currentErrorMessageDict(self):
        return getattr(self._threadState, "currentErrorMessageDict", None)

    @_currentErrorMessageDict.setter
    def _currentErrorMessageDict(self, value):
        self._threadState.currentErrorMessageDict = value

    #################################################################### private functions
    # "databaseSettings"] = {
    # "type": "mysql",
    # "host": "localhost",
    # "port": 8080,
    # "databaseName": "SpoolManagerDatabase",
    # "user": "",
    # "password": ""

    def _buildDatabaseConnection(self, databaseSettings=None):
        # Builds an unbound, unconnected database object for the given settings (default:
        # the active ones). Callers that only look at another database - metadata, a
        # connection test - query it through query.bind(database) and never bind the
        # models.
        if databaseSettings is None:
            databaseSettings = self._databaseSettings
        database = None
        if not databaseSettings.useExternal:
            # local database`
            database = SqliteDatabase(databaseSettings.fileLocation)
            # The one of SQLite leaves umlauts as they are: "öl" did not find "Öl-Grün".
            database.register_function(_lowerCase, "LOWER", 1)
        else:
            databaseType = databaseSettings.type
            databaseName = databaseSettings.name
            host = databaseSettings.host
            port = int(databaseSettings.port)
            user = databaseSettings.user
            password = databaseSettings.password
            if "postgres" == databaseType:
                # Connect to a Postgres database. Its driver has no limit of its own: a
                # server that does not answer held up every request, the end of a print
                # and the start of OctoPrint for minutes, or for ever.
                database = _ExternalPostgresqlDatabase(
                    databaseName,
                    user=user,
                    password=password,
                    host=host,
                    port=port,
                    connect_timeout=CONNECT_TIMEOUT,
                )
            else:
                # Connect to a MySQL database on network. Its driver only limits the wait
                # for the connection, not for the first answer.
                database = _ReconnectingMySQLDatabase(
                    databaseName,
                    user=user,
                    password=password,
                    host=host,
                    port=port,
                    read_timeout=READ_TIMEOUT,
                )

        return database

    @staticmethod
    def _connectionSignature(databaseSettings):
        # What identifies the database a settings object points at. Computed from the
        # current values on every connect, so a settings object changed in place is
        # noticed just like a replaced one.
        if databaseSettings is None:
            return None
        if not databaseSettings.useExternal:
            return ("sqlite", databaseSettings.fileLocation)
        return (
            databaseSettings.type,
            databaseSettings.host,
            str(databaseSettings.port),
            databaseSettings.name,
            databaseSettings.user,
            databaseSettings.password,
        )

    def _getOrBuildBoundDatabase(self):
        # Builds and binds a database object only when the settings point at a different
        # database than the current object does. It used to be rebuilt and re-bound on
        # every connect: each call got an object of its own and re-pointed the
        # process-wide model binding at it, so a request running in parallel suddenly
        # queried through an object it had never connected - its transaction on one
        # object, its writes on another.
        signature = self._connectionSignature(self._databaseSettings)
        with self._databaseBuildLock:
            if self._database is None or signature != self._databaseSignature:
                previousDatabase = self._database
                database = self._buildDatabaseConnection()
                DatabaseManager.db = database
                database.bind(MODELS)
                self._database = database
                self._databaseSignature = signature
                self._lastKnownSpools = {}
                if previousDatabase is not None:
                    # only this thread's connection can be closed from here; other threads
                    # drop theirs with the object
                    try:
                        if (
                            not previousDatabase.is_closed()
                            and not previousDatabase.in_transaction()
                        ):
                            previousDatabase.close()
                    except Exception:
                        pass  # ignore close exception
            return self._database

    @staticmethod
    def _limitWaiting(database):
        # Gives up on a server that accepts the connection but never answers, which would
        # otherwise keep the request waiting for ever.
        if isinstance(database, MySQLDatabase):
            database.connect_params.update(
                connect_timeout=LOOK_CONNECT_TIMEOUT, read_timeout=LOOK_READ_TIMEOUT
            )
        elif isinstance(database, PostgresqlDatabase):
            # Includes the login; the driver has no limit for a single answer.
            database.connect_params.update(connect_timeout=LOOK_CONNECT_TIMEOUT)

    @contextlib.contextmanager
    def _separateDatabase(self, databaseSettings, limitWaiting=False):
        # A connection of its own to the database the settings point at, for work on a
        # database other than - or besides - the active one: the Storage tab's metadata
        # and its admin actions. Queries inside are bound to it explicitly
        # (query.bind(database)), so the process-wide model binding and every other thread
        # using it stay untouched. Switching the active settings instead sent every
        # request running meanwhile - the sidebar, the spool dialog, the usage a finishing
        # print books - to that database.
        database = self._buildDatabaseConnection(databaseSettings)
        if limitWaiting:
            self._limitWaiting(database)
        database.connect()
        if isinstance(self._database, _DeadServerMixin) and self.isActiveDatabase(
            databaseSettings
        ):
            self._database.endPause()  # it answers again
        try:
            yield database
        finally:
            database.close()

    @staticmethod
    def _readSchemeVersion(database):
        return (
            PluginMetaDataModel.select()
            .where(
                PluginMetaDataModel.key == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
            )
            .bind(database)
            .get()
            .value
        )

    def readSchemeVersion(self, databaseSettings):
        """Return the schema version of the given database, or None if unreadable."""
        # The scheme version of the database the settings point at, over a connection of
        # its own - see _separateDatabase(). None when it cannot be read or is no number.
        try:
            with self._separateDatabase(databaseSettings) as database:
                return int(str(self._readSchemeVersion(database)).strip())
        except Exception as e:
            self._logger.warning("Could not read the database scheme version: " + str(e))
            return None

    @staticmethod
    def _copySQLiteFile(sourcePath, targetPath):
        # Copies a SQLite database through SQLite's backup API rather than as a plain
        # file. A file copy took no notice of other connections: taken from a database
        # being written it could come out torn, and copied over one it went underneath
        # connections that still had the file open - their next commit then wrote their
        # pages into the new content. The backup API takes SQLite's own locks and waits
        # while the target is busy. The source is opened read-only, so a missing one
        # raises instead of being created empty.
        sourceUri = pathlib.Path(os.path.abspath(sourcePath)).as_uri() + "?mode=ro"
        source = sqlite3.connect(sourceUri, uri=True)
        try:
            target = sqlite3.connect(targetPath)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()

    def _createDatabase(self, forceCreateTables):

        if forceCreateTables:
            self._logger.info("Creating new database-tables, because FORCE == TRUE!")
            self._createDatabaseTables()
        else:
            # check, if we need an scheme upgrade
            self._createOrUpgradeSchemeIfNecessary()

        self._logger.info("Database created-check done")

    def _createOrUpgradeSchemeIfNecessary(self):

        self._logger.info("Check if database-scheme upgrade needed...")
        # Asked of the database, not read from the error text of a failed query: a server
        # answers in its own language, and "... does not exist" is also what peewee says
        # about a missing version row. The spools next to that one were deleted here.
        if not self._tableExists(self._database, SpoolModel):
            self._logger.info("Database has no tables yet, creating them")
            try:
                self._createTables(self._database)
            except Exception:
                if not self._tableExists(self._database, SpoolModel):
                    raise
                self._logger.info(
                    "Another OctoPrint has created the tables at the same moment"
                )

        schemeVersionFromDatabase = self._readOrRestoreSchemeVersion()

        if schemeVersionFromDatabase is not None:
            currentDatabaseSchemeVersion = schemeVersionFromDatabase
            if currentDatabaseSchemeVersion < CURRENT_DATABASE_SCHEME_VERSION:
                # auto upgrade done only for local database
                if self._databaseSettings.useExternal:
                    self._logger.warning(
                        "Scheme upgrade is only done for local database. The Storage tab "
                        "in the plugin settings has the upgrade of an external one."
                    )
                    self._schemeUpgradeNeeded = True
                    return

                # evautate upgrade steps (from 1-2 , 1...6)
                self._logger.info(
                    "We need to upgrade the database scheme from: '"
                    + str(currentDatabaseSchemeVersion)
                    + "' to: '"
                    + str(CURRENT_DATABASE_SCHEME_VERSION)
                    + "'"
                )

                try:
                    self.backupDatabaseFile()
                    self._upgradeDatabase(
                        currentDatabaseSchemeVersion, CURRENT_DATABASE_SCHEME_VERSION
                    )
                except Exception as e:
                    self._logger.error("Error during database upgrade!!!!")
                    self._logger.exception(e)
                    return
                self._logger.info("...Database-scheme successfully upgraded.")
                self._schemeUpgradeNeeded = False
            else:
                self._logger.info("...Database-scheme upgraded not needed.")
                self._schemeUpgradeNeeded = False

    def _readOrRestoreSchemeVersion(self):
        # The scheme version of the active database. Without a readable one the table
        # decides: one with every column of the current version is of that version, and
        # the number is stored again. Any other database stays as it is - creating its
        # tables anew would delete the spools - and the answer is None.
        storedVersion = None
        if self._tableExists(self._database, PluginMetaDataModel):
            row = PluginMetaDataModel.get_or_none(
                PluginMetaDataModel.key == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
            )
            storedVersion = None if row is None else row.value
        try:
            # The whole value: its first character alone made every version from 10 on a
            # version 1.
            schemeVersion = int(str(storedVersion).strip())
            self._logger.info("Current databasescheme: " + str(schemeVersion))
            return schemeVersion
        except ValueError:
            self._logger.warning(
                "The database has no readable scheme version: " + repr(storedVersion)
            )

        missingColumns = set(SpoolModel._meta.columns) - self._columnNames(
            self._database, SpoolModel
        )
        if missingColumns:
            self._logger.error(
                "The database is not upgraded: its scheme version is unknown, and it "
                "lacks the columns " + ", ".join(sorted(missingColumns))
            )
            return None
        with self._database.atomic():
            SchemaManager(PluginMetaDataModel, database=self._database).create_table(
                safe=True
            )
            self._storeSchemeVersion(self._database)
        self._logger.info(
            "Stored scheme version " + str(CURRENT_DATABASE_SCHEME_VERSION) + " again"
        )
        return CURRENT_DATABASE_SCHEME_VERSION

    def _upgradeDatabase(self, currentDatabaseSchemeVersion, targetDatabaseSchemeVersion):

        migrationFunctions = [
            self._upgradeFrom1To2,
            self._upgradeFrom2To3,
            self._upgradeFrom3To4,
            self._upgradeFrom4To5,
            self._upgradeFrom5To6,
            self._upgradeFrom6To7,
            self._upgradeFrom7To8,
            self._upgradeFrom8To9,
            self._upgradeFrom9To10,
            self._upgradeFrom10To11,
            self._upgradeFrom11To12,
            self._upgradeFrom12To13,
            self._upgradeFrom13To14,
        ]

        for migrationMethodIndex in range(
            currentDatabaseSchemeVersion - 1, targetDatabaseSchemeVersion - 1
        ):
            self._logger.info(
                "Database migration from '"
                + str(migrationMethodIndex + 1)
                + "' to '"
                + str(migrationMethodIndex + 2)
                + "'"
            )
            migrationFunctions[migrationMethodIndex]()
            pass
        pass

    def _upgradeFrom13To14(self):
        self._logger.info(" Starting 13 -> 14")
        # What is changed:
        # - rfidTagKeySource = CharField(null=True) # since V14
        # Records that a spool's rfidTagKey was taught in by the plugin itself after
        # writing a TigerTag/OpenPrintTag ("ownWrite"), so reading such a tag back is not
        # flagged as a foreign tag that merely shares the key - see
        # common/RfidKeyCollision.py. Same shape as the 9 -> 10 migration:
        # database-agnostic and idempotent through the column check, since several
        # OctoPrint instances may share one external database.
        columnNames = [
            column.name for column in self._database.get_columns("spo_spoolmodel")
        ]
        if "rfidTagKeySource" in columnNames:
            self._logger.info(
                "  column 'rfidTagKeySource' already present, skipping ALTER TABLE"
            )
        else:
            self._database.execute_sql(
                "ALTER TABLE spo_spoolmodel ADD COLUMN rfidTagKeySource VARCHAR(255)"
            )

        PluginMetaDataModel.update(value="14").where(
            PluginMetaDataModel.key == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
        ).execute()

        self._logger.info(" Successfully 13 -> 14")

    def _upgradeFrom12To13(self):
        self._logger.info(" Starting 12 -> 13")
        # What is changed:
        # - colorName values normalized to Title Case
        # Before this version, colors picked via the built-in color picker used
        # tinycolor's lowercase CSS names (e.g. "red"), while colors picked from
        # SpoolmanDB kept SpoolmanDB's Title Case names (e.g. "Galaxy Purple"). The mixed
        # casing made the color filter show the same color twice. Same shape as the 6 -> 7
        # migration: iterate all spools and rewrite the field in place.
        with self._database.atomic() as transaction:  # Opens new transaction.
            try:
                # Only the columns needed, see _recalculateRemainingWeights(): no name was
                # ever normalized.
                spoolRows = list(
                    SpoolModel.select(SpoolModel.databaseId, SpoolModel.colorName)
                    .where(SpoolModel.colorName.is_null(False))
                    .tuples()
                )
                for databaseId, colorName in spoolRows:
                    titleCased = re.sub(
                        r"\S+",
                        lambda match: match.group(0)[0].upper() + match.group(0)[1:],
                        colorName,
                    )
                    if titleCased != colorName:
                        SpoolModel.update(colorName=titleCased).where(
                            SpoolModel.databaseId == databaseId
                        ).execute()

                localSchemeVersionFromDatabaseModel = PluginMetaDataModel.get(
                    PluginMetaDataModel.key
                    == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
                )
                localSchemeVersionFromDatabaseModel.value = "13"
                localSchemeVersionFromDatabaseModel.save()

                # do explicit commit
                transaction.commit()
            except Exception:
                # Because this block of code is wrapped with "atomic", a
                # new transaction will begin automatically after the call
                # to rollback().
                transaction.rollback()
                self._logger.exception(
                    "Could not normalize colorName during scheme update from 12 To 13:"
                )

                return
            pass
        self._logger.info(" Successfully 12 -> 13")

    def _upgradeFrom11To12(self):
        self._logger.info(" Starting 11 -> 12")
        # What is changed:
        # - dryingTemperature = IntegerField(null=True) # since V12
        # - dryingTime = IntegerField(null=True)        # since V12, hours
        # - td = FloatField(null=True)                  # since V12, mm
        # Added for the vendor RFID tag reading: most tags carry drying values (and some a
        # TD value) that previously had nowhere to go. Same shape as the 10 -> 11
        # migration: database-agnostic (local SQLite and external MySQL/PostgreSQL) and
        # made idempotent by the column check, since several OctoPrint instances may share
        # one external database and run this migration in turn.
        columnNames = [
            column.name for column in self._database.get_columns("spo_spoolmodel")
        ]
        # td is a REAL: unlike the two drying values it is a measured optical property,
        # not a whole-number setpoint.
        for columnName, columnType in (
            ("dryingTemperature", "INTEGER"),
            ("dryingTime", "INTEGER"),
            ("td", "REAL"),
        ):
            if columnName in columnNames:
                self._logger.info(
                    "  column '" + columnName + "' already present, skipping ALTER TABLE"
                )
            else:
                self._database.execute_sql(
                    "ALTER TABLE spo_spoolmodel ADD COLUMN "
                    + columnName
                    + " "
                    + columnType
                )

        PluginMetaDataModel.update(value="12").where(
            PluginMetaDataModel.key == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
        ).execute()

        self._logger.info(" Successfully 11 -> 12")

    def _upgradeFrom10To11(self):
        self._logger.info(" Starting 10 -> 11")
        # What is changed:
        # - minTemperature = IntegerField(null=True) # since V11
        # - maxTemperature = IntegerField(null=True) # since V11
        # - minBedTemperature = IntegerField(null=True) # since V11
        # - maxBedTemperature = IntegerField(null=True) # since V11
        # Database-agnostic migration (local SQLite and external MySQL/PostgreSQL), column
        # check makes the migration idempotent (several OctoPrint instances may share one
        # external database)
        columnNames = [
            column.name for column in self._database.get_columns("spo_spoolmodel")
        ]
        for columnName in (
            "minTemperature",
            "maxTemperature",
            "minBedTemperature",
            "maxBedTemperature",
        ):
            if columnName in columnNames:
                self._logger.info(
                    "  column '" + columnName + "' already present, skipping ALTER TABLE"
                )
            else:
                self._database.execute_sql(
                    "ALTER TABLE spo_spoolmodel ADD COLUMN " + columnName + " INTEGER"
                )

        PluginMetaDataModel.update(value="11").where(
            PluginMetaDataModel.key == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
        ).execute()

        self._logger.info(" Successfully 10 -> 11")

    def _upgradeFrom9To10(self):
        self._logger.info(" Starting 9 -> 10")
        # What is changed:
        # - rfidTagKey = CharField(null=True, index=True) # since V10
        # Database-agnostic migration (local SQLite and external MySQL/PostgreSQL), column
        # check makes the migration idempotent (several OctoPrint instances may share one
        # external database)
        columnNames = [
            column.name for column in self._database.get_columns("spo_spoolmodel")
        ]
        if "rfidTagKey" in columnNames:
            self._logger.info(
                "  column 'rfidTagKey' already present, skipping ALTER TABLE"
            )
        else:
            self._database.execute_sql(
                "ALTER TABLE spo_spoolmodel ADD COLUMN rfidTagKey VARCHAR(255)"
            )

        PluginMetaDataModel.update(value="10").where(
            PluginMetaDataModel.key == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
        ).execute()

        self._logger.info(" Successfully 9 -> 10")

    def _upgradeFrom8To9(self):
        self._logger.info(" Starting 8 -> 9")
        # What is changed:
        # - finish = CharField(null=True) # since V9
        # Database-agnostic migration (local SQLite and external MySQL/PostgreSQL), column
        # check makes the migration idempotent (several OctoPrint instances may share one
        # external database)
        columnNames = [
            column.name for column in self._database.get_columns("spo_spoolmodel")
        ]
        if "finish" in columnNames:
            self._logger.info("  column 'finish' already present, skipping ALTER TABLE")
        else:
            self._database.execute_sql(
                "ALTER TABLE spo_spoolmodel ADD COLUMN finish VARCHAR(255)"
            )

        PluginMetaDataModel.update(value="9").where(
            PluginMetaDataModel.key == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
        ).execute()

        self._logger.info(" Successfully 8 -> 9")

    def _upgradeFrom7To8(self):
        self._logger.info(" Starting 7 -> 8")
        # What is changed:
        # - batchNumber = CharField(null=True) # since V8
        # Unlike the legacy migrations this one is database-agnostic (local SQLite and
        # external MySQL/PostgreSQL): it uses the already open peewee connection instead
        # of a direct sqlite3 connection.

        # column check makes the migration idempotent (several OctoPrint instances may
        # share one external database)
        columnNames = [
            column.name for column in self._database.get_columns("spo_spoolmodel")
        ]
        if "batchNumber" in columnNames:
            self._logger.info(
                "  column 'batchNumber' already present, skipping ALTER TABLE"
            )
        else:
            self._database.execute_sql(
                "ALTER TABLE spo_spoolmodel ADD COLUMN batchNumber VARCHAR(255)"
            )

        PluginMetaDataModel.update(value="8").where(
            PluginMetaDataModel.key == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
        ).execute()

        self._logger.info(" Successfully 7 -> 8")

    @staticmethod
    def _recalculateRemainingWeights():
        # Only the columns needed: a table of the versions that call this lacks those
        # added later, and reading whole spools failed on them - no weight was ever
        # calculated.
        spoolRows = list(
            SpoolModel.select(
                SpoolModel.databaseId, SpoolModel.totalWeight, SpoolModel.usedWeight
            ).tuples()
        )
        for databaseId, totalWeight, usedWeight in spoolRows:
            remainingWeight = Transformer.calculateRemainingWeight(
                usedWeight, totalWeight
            )
            if remainingWeight is not None:
                SpoolModel.update(remainingWeight=remainingWeight).where(
                    SpoolModel.databaseId == databaseId
                ).execute()

    def _upgradeFrom6To7(self):
        self._logger.info(" Starting 6 -> 7")
        # What is changed:
        # - Recalculate remaining weight

        self._logger.info("  try to calculate remaining weight.")

        #  Calculate the remaining weight for all current spools
        with self._database.atomic() as transaction:  # Opens new transaction.
            try:
                self._recalculateRemainingWeights()

                localSchemeVersionFromDatabaseModel = PluginMetaDataModel.get(
                    PluginMetaDataModel.key
                    == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
                )
                localSchemeVersionFromDatabaseModel.value = "7"
                localSchemeVersionFromDatabaseModel.save()

                # do explicit commit
                transaction.commit()
            except Exception:
                # Because this block of code is wrapped with "atomic", a
                # new transaction will begin automatically after the call
                # to rollback().
                transaction.rollback()
                self._logger.exception(
                    "Could not calculate remainingWeight during scheme update from 6 To "
                    "7:"
                )

                return
            pass
        self._logger.info(" Successfully 6 -> 7")

    def _upgradeFrom5To6(self):
        self._logger.info(" Starting 5 -> 6")
        # What is changed:
        # - Recalculate remaining weight
        # - offsetTemperature = IntegerField(null=True)  # since V6
        # - offsetBedTemperature = IntegerField(null=True)  # since V6
        # - offsetEnclosureTemperature = IntegerField(null=True)  # since V6

        connection = sqlite3.connect(self._databaseSettings.fileLocation)
        cursor = connection.cursor()

        sql = """
        PRAGMA foreign_keys=off;
        BEGIN TRANSACTION;

            ALTER TABLE 'spo_spoolmodel' ADD 'offsetTemperature' INTEGER;
            ALTER TABLE 'spo_spoolmodel' ADD 'offsetBedTemperature' INTEGER;
            ALTER TABLE 'spo_spoolmodel' ADD 'offsetEnclosureTemperature' INTEGER;

            UPDATE 'spo_pluginmetadatamodel' SET value=6 WHERE
                key='databaseSchemeVersion';
        COMMIT;
        PRAGMA foreign_keys=on;
        """
        cursor.executescript(sql)
        connection.close()

        self._logger.info("  try to calculate remaining weight.")
        #  Calculate the remaining weight for all current spools
        with self._database.atomic() as transaction:  # Opens new transaction.
            try:
                self._recalculateRemainingWeights()
                # do explicit commit
                transaction.commit()
            except Exception as e:
                # Because this block of code is wrapped with "atomic", a
                # new transaction will begin automatically after the call
                # to rollback().
                transaction.rollback()
                self._logger.exception(
                    "Could not calculate remainingWeight during scheme update from 5 To "
                    "6:" + str(e)
                )

                return
            pass

        self._logger.info(" Successfully 5 -> 6")
        pass

    def _upgradeFrom4To5(self):
        self._logger.info(" Starting 4 -> 5")
        # What is changed: SpoolModel (needed, because last script created a new table and
        # altering was already done
        # - materialCharacteristic = CharField(null=True, index=True) # strong, soft,... #
        #   since V4: new
        # - material = CharField(null=True, index=True)	# since V4: added index
        # - vendor = CharField(null=True, index=True) # since V4: added index
        connection = sqlite3.connect(self._databaseSettings.fileLocation)
        cursor = connection.cursor()

        self._executeSQLQuietly(
            cursor, "ALTER TABLE 'spo_spoolmodel' ADD 'updated' DATETIME"
        )
        self._executeSQLQuietly(
            cursor, "ALTER TABLE 'spo_spoolmodel' ADD 'originator' CHAR(60)"
        )
        self._executeSQLQuietly(
            cursor,
            "ALTER TABLE 'spo_spoolmodel' ADD 'materialCharacteristic' VARCHAR(255)",
        )
        self._executeSQLQuietly(
            cursor, "ALTER TABLE 'spo_spoolmodel' ADD 'isActive' INTEGER"
        )
        self._executeSQLQuietly(cursor, "UPDATE 'spo_spoolmodel' SET isActive=1")
        self._executeSQLQuietly(
            cursor,
            "CREATE INDEX spoolmodel_materialCharacteristic ON spo_spoolmodel "
            "(materialCharacteristic)",
        )
        self._executeSQLQuietly(
            cursor, "CREATE INDEX spoolmodel_material ON spo_spoolmodel (material)"
        )
        self._executeSQLQuietly(
            cursor, "CREATE INDEX spoolmodel_vendor ON spo_spoolmodel (vendor)"
        )

        self._executeSQLQuietly(
            cursor,
            "UPDATE 'spo_pluginmetadatamodel' SET value=5 WHERE "
            "key='databaseSchemeVersion'",
        )

        # sql = """
        # PRAGMA foreign_keys=off;
        # BEGIN TRANSACTION;
        #
        # 	ALTER TABLE 'spo_spoolmodel' ADD 'updated' DATETIME;
        # 	ALTER TABLE 'spo_spoolmodel' ADD 'originator' CHAR(60);
        # 	ALTER TABLE 'spo_spoolmodel' ADD 'materialCharacteristic' VARCHAR(255);
        # 	ALTER TABLE 'spo_spoolmodel' ADD 'isActive' INTEGER;
        # 	UPDATE 'spo_spoolmodel' SET isActive=1;
        #
        # 	CREATE INDEX spoolmodel_materialCharacteristic ON spo_spoolmodel
        # 	    (materialCharacteristic);
        # 	CREATE INDEX spoolmodel_material ON spo_spoolmodel (material);
        # 	CREATE INDEX spoolmodel_vendor ON spo_spoolmodel (vendor);
        #
        # 	UPDATE 'spo_pluginmetadatamodel' SET value=5 WHERE
        # 	    key='databaseSchemeVersion';
        # COMMIT;
        # PRAGMA foreign_keys=on;
        # """
        # cursor.executescript(sql)

        connection.close()

        self._logger.info(" Successfully 4 -> 5")
        pass

    def _executeSQLQuietly(self, cursor, sqlStatement):
        try:
            cursor.execute(sqlStatement)
        except Exception as e:
            self._logger.error(sqlStatement)
            self._logger.exception(e)

    def _upgradeFrom4To5_HACK(self, sqlStatement):

        connection = sqlite3.connect(self._databaseSettings.fileLocation)
        cursor = connection.cursor()

        sql = """
        PRAGMA foreign_keys=off;
        BEGIN TRANSACTION;
        """

        # ALTER TABLE 'spo_spoolmodel' ADD 'updated' DATETIME;
        # ALTER TABLE 'spo_spoolmodel' ADD 'originator' CHAR(60);
        # ALTER TABLE 'spo_spoolmodel' ADD 'materialCharacteristic' VARCHAR(255);
        # ALTER TABLE 'spo_spoolmodel' ADD 'isActive' INTEGER;
        # UPDATE 'spo_spoolmodel' SET isActive=1;
        #
        # CREATE INDEX spoolmodel_materialCharacteristic ON spo_spoolmodel
        # (materialCharacteristic); CREATE INDEX spoolmodel_material ON spo_spoolmodel
        # (material); CREATE INDEX spoolmodel_vendor ON spo_spoolmodel (vendor);
        #
        # UPDATE 'spo_pluginmetadatamodel' SET value=5 WHERE key='databaseSchemeVersion';

        sql = (
            sql
            + """
        COMMIT;
        PRAGMA foreign_keys=on;
        """
        )
        cursor.executescript(sql)

        connection.close()

    def _upgradeFrom3To4(self):
        self._logger.info(" Starting 3 -> 4")
        # What is changed:
        # BaseModel, so add to all tables
        # - updated = DateTimeField(default=datetime.datetime.now)
        # - version = SmallIntegerField(null=True)
        # - originator = FixedCharField(null=True, max_length=60)
        # SpoolModel
        # - materialCharacteristic = CharField(null=True, index=True) # strong, soft,... #
        #   since V4: new
        # - material = CharField(null=True, index=True)	# since V4: added index
        # - vendor = CharField(null=True, index=True) # since V4: added index
        # - encloser -> rename to enclosureTemperature
        #               ALTER TABLE spo_spoolmodel RENAME COLUMN encloserTemperature to
        #                   enclosureTemperature; not working
        #               SQLite did not support the ALTER TABLE RENAME COLUMN syntax before
        #                   version 3.25.0.
        #               see
        #                   https://www.sqlitetutorial.net/sqlite-rename-column/#:~:text=SQLite%20did%20not%20support%20the,the%20version%20lower%20than%203.25.
        connection = sqlite3.connect(self._databaseSettings.fileLocation)
        cursor = connection.cursor()

        # SCHROTT!!!!! zuerst 'ALTER' und dann eine neue Tabelle erstellen ohne die
        # ALTER-Spalten, SUPER !!!!
        sql = """
        PRAGMA foreign_keys=off;
        BEGIN TRANSACTION;

            ALTER TABLE 'spo_pluginmetadatamodel' ADD 'updated' DATETIME;
            ALTER TABLE 'spo_pluginmetadatamodel' ADD 'version' INTEGER;
            ALTER TABLE 'spo_pluginmetadatamodel' ADD 'originator' CHAR(60);
            UPDATE 'spo_pluginmetadatamodel' SET version=1;

            ALTER TABLE 'spo_spoolmodel' ADD 'updated' DATETIME;
            ALTER TABLE 'spo_spoolmodel' ADD 'originator' CHAR(60);
            ALTER TABLE 'spo_spoolmodel' ADD 'materialCharacteristic' VARCHAR(255);
            ALTER TABLE 'spo_spoolmodel' ADD 'isActive' INTEGER;
            UPDATE 'spo_spoolmodel' SET isActive=1;

            CREATE INDEX spoolmodel_materialCharacteristic ON spo_spoolmodel
                (materialCharacteristic);
            CREATE INDEX spoolmodel_material ON spo_spoolmodel (material);
            CREATE INDEX spoolmodel_vendor ON spo_spoolmodel (vendor);

            ALTER TABLE 'spo_spoolmodel' RENAME TO 'spo_spoolmodel_old';
            CREATE TABLE "spo_spoolmodel" (
                "databaseId" INTEGER NOT NULL PRIMARY KEY,
                "created" DATETIME NOT NULL,
                "isTemplate" INTEGER,
                "displayName" VARCHAR(255),
                "vendor" VARCHAR(255),
                "material" VARCHAR(255),
                "density" REAL,
                "diameter" REAL,
                "colorName" VARCHAR(255),
                "color" VARCHAR(255),
                "temperature" INTEGER,
                "totalWeight" REAL,
                "usedWeight" REAL,
                "remainingWeight" REAL,
                "usedLength" INTEGER,
                "code" VARCHAR(255),
                "firstUse" DATETIME,
                "lastUse" DATETIME,
                "purchasedFrom" VARCHAR(255),
                "purchasedOn" DATE,
                "cost" REAL,
                "costUnit" VARCHAR(255),
                "labels" TEXT,
                "noteText" TEXT,
                "noteDeltaFormat" TEXT,
                "noteHtml" TEXT,
                'version' INTEGER,
                'diameterTolerance' REAL,
                'spoolWeight' REAL,
                'flowRateCompensation' INTEGER,
                'bedTemperature' INTEGER,
                'enclosureTemperature' INTEGER,
                'totalLength' INTEGER);

                INSERT INTO 'spo_spoolmodel'
                (databaseId, created, isTemplate, displayName, vendor, material, density,
                    diameter, diameter, colorName, color, temperature, totalWeight,
                    usedWeight, remainingWeight, usedLength, code, firstUse, lastUse,
                    purchasedFrom, purchasedOn, cost, costUnit, labels, noteText,
                    noteDeltaFormat, noteHtml, version, diameterTolerance, spoolWeight,
                    flowRateCompensation, bedTemperature, enclosureTemperature,
                    totalLength)
                  SELECT databaseId, created, isTemplate, displayName, vendor, material,
                      density, diameter, diameter, colorName, color, temperature,
                      totalWeight, usedWeight, remainingWeight, usedLength, code,
                      firstUse, lastUse, purchasedFrom, purchasedOn, cost, costUnit,
                      labels, noteText, noteDeltaFormat, noteHtml, version,
                      diameterTolerance, spoolWeight, flowRateCompensation,
                      bedTemperature, encloserTemperature, totalLength
                  FROM 'spo_spoolmodel_old';

                DROP TABLE 'spo_spoolmodel_old';

            UPDATE 'spo_pluginmetadatamodel' SET value=4 WHERE
                key='databaseSchemeVersion';
        COMMIT;
        PRAGMA foreign_keys=on;
        """
        cursor.executescript(sql)

        connection.close()

        self._logger.info(" Successfully 3 -> 4")
        pass

    def _upgradeFrom2To3(self):
        self._logger.info(" Starting 2 -> 3")
        # What is changed:
        # - version = IntegerField(null=True)  # since V3
        # - diameterTolerance = FloatField(null=True)  # since V3
        # - flowRateCompensation = IntegerField(null=True)  # since V3
        # - bedTemperature = IntegerField(null=True)  # since V3
        # - enclosureTemperature = IntegerField(null=True)  # since V3

        connection = sqlite3.connect(self._databaseSettings.fileLocation)
        cursor = connection.cursor()

        sql = """
        PRAGMA foreign_keys=off;
        BEGIN TRANSACTION;

            ALTER TABLE 'spo_spoolmodel' ADD 'version' INTEGER;
            ALTER TABLE 'spo_spoolmodel' ADD 'diameterTolerance' REAL;
            ALTER TABLE 'spo_spoolmodel' ADD 'spoolWeight' REAL;
            ALTER TABLE 'spo_spoolmodel' ADD 'flowRateCompensation' INTEGER;
            ALTER TABLE 'spo_spoolmodel' ADD 'bedTemperature' INTEGER;
            ALTER TABLE 'spo_spoolmodel' ADD 'encloserTemperature' INTEGER;
            ALTER TABLE 'spo_spoolmodel' ADD 'totalLength' INTEGER;

            UPDATE 'spo_spoolmodel' SET version=1;

            UPDATE 'spo_pluginmetadatamodel' SET value=3 WHERE
                key='databaseSchemeVersion';
        COMMIT;
        PRAGMA foreign_keys=on;
        """
        cursor.executescript(sql)

        connection.close()

        self._logger.info(" Successfully 2 -> 3")
        pass

    def _upgradeFrom1To2(self):
        self._logger.info(" Starting 1 -> 2")
        # What is changed:
        # - SpoolModel: Add Column remainingWeight (needed for filtering, sorting)
        connection = sqlite3.connect(self._databaseSettings.fileLocation)
        cursor = connection.cursor()

        sql = """
        PRAGMA foreign_keys=off;
        BEGIN TRANSACTION;

            ALTER TABLE 'spo_spoolmodel' ADD 'remainingWeight' REAL;

            UPDATE 'spo_pluginmetadatamodel' SET value=2 WHERE
                key='databaseSchemeVersion';
        COMMIT;
        PRAGMA foreign_keys=on;
        """
        cursor.executescript(sql)

        connection.close()
        self._logger.info(
            "Database 'altered' successfully. Try to calculate remaining weight."
        )
        #  Calculate the remaining weight for all current spools
        with self._database.atomic() as transaction:  # Opens new transaction.
            try:
                self._recalculateRemainingWeights()

                # do explicit commit
                transaction.commit()
            except Exception as e:
                # Because this block of code is wrapped with "atomic", a
                # new transaction will begin automatically after the call
                # to rollback().
                transaction.rollback()
                self._logger.exception(
                    "Could not upgrade database scheme from 1 To 2:" + str(e)
                )

                self._passMessageToClient(
                    "error",
                    "DatabaseManager",
                    "Could not upgrade database scheme V1 to V2. See OctoPrint.log for "
                    "details!",
                )
            pass

        self._logger.info(" Successfully 1 -> 2")
        pass

    def _createDatabaseTables(self, database=None):
        self._logger.info("Creating new database tables for spoolmanager-plugin")
        if database is not None:
            # A database of the caller's own (see _separateDatabase), connected by the
            # caller.
            self._recreateTables(database)
            return

        self._database.connect(reuse_if_open=True)
        self._database.drop_tables(MODELS)
        self._database.create_tables(MODELS)

        PluginMetaDataModel.create(
            key=PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION,
            value=CURRENT_DATABASE_SCHEME_VERSION,
        )
        self.closeDatabase()

    @staticmethod
    def _recreateTables(database):
        # Database.drop_tables()/create_tables() would not do here: they act through each
        # model's own - process-wide - binding, whichever database they are called on. A
        # SchemaManager per model takes the database explicitly; the guards are the ones
        # Model.drop_table()/create_table() apply.
        for model in reversed(sort_models(MODELS)):
            tableName = model._meta.table.__name__
            if not database.safe_drop_index and not database.table_exists(
                tableName, model._meta.schema
            ):
                continue
            SchemaManager(model, database=database).drop_all(safe=True)
        DatabaseManager._createTables(database)

    @staticmethod
    def _createTables(database):
        # see _recreateTables() for the SchemaManager and the guard
        #
        # All of it or nothing, except in MySQL, which cannot take back a CREATE TABLE.
        with database.atomic():
            for model in sort_models(MODELS):
                tableName = model._meta.table.__name__
                if not database.safe_create_index and database.table_exists(
                    tableName, model._meta.schema
                ):
                    continue
                SchemaManager(model, database=database).create_all(safe=True)
            DatabaseManager._storeSchemeVersion(database)

    @staticmethod
    def _storeSchemeVersion(database):
        # The version of tables made by this plugin version, in place of any other.
        PluginMetaDataModel.delete().where(
            PluginMetaDataModel.key == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
        ).bind(database).execute()
        DatabaseManager._insertRow(
            database,
            PluginMetaDataModel,
            {
                "key": PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION,
                "value": CURRENT_DATABASE_SCHEME_VERSION,
            },
        )

    @staticmethod
    def _insertRow(database, model, fieldData):
        # insert() asks for the new id the way of the database the model is bound to. With
        # PostgreSQL in use that is a RETURNING clause, which MySQL rejects and SQLite
        # answers in a way peewee does not expect there; returning() without columns
        # takes it out again.
        model.insert(**fieldData).returning().bind(database).execute()

    @staticmethod
    def _tableExists(database, model):
        # Whether a query on the model finds a table. PostgreSQL searches all schemas of
        # the search path, peewee's table_exists() only one of them ("public", from 4.5
        # on the first): tables in another one were taken for missing, and copying the
        # local spools replaced them.
        if isinstance(database, PostgresqlDatabase):
            return DatabaseManager._postgresTable(database, model) is not None
        # by its name: before 3.14.10 peewee does not find the table of a model
        return database.table_exists(model._meta.table_name)

    @staticmethod
    def _postgresTable(database, model):
        # The id of the table a query on the model finds, None if there is none.
        return database.execute_sql(
            "SELECT to_regclass(%s)::oid", ('"' + model._meta.table_name + '"',)
        ).fetchone()[0]

    @staticmethod
    def _requireRightToCreateTables(database):
        # From PostgreSQL 15 on only the owner of a database may create tables in it,
        # unless told otherwise. Any other user passed the connection test, and then no
        # spool could be saved.
        if not isinstance(database, PostgresqlDatabase):
            return
        # NULL without any schema in the search path
        if not database.execute_sql(
            "SELECT has_schema_privilege(current_schema(), 'CREATE')"
        ).fetchone()[0]:
            raise PermissionError("no right to create tables in the current schema")

    @staticmethod
    def _columnNames(database, model):
        if isinstance(database, PostgresqlDatabase):
            cursor = database.execute_sql(
                "SELECT attname FROM pg_attribute "
                "WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped",
                (DatabaseManager._postgresTable(database, model),),
            )
            return {row[0] for row in cursor.fetchall()}
        return {column.name for column in database.get_columns(model._meta.table_name)}

    @staticmethod
    def _advanceIdSequence(database):
        # PostgreSQL takes the id of a new spool from a sequence, and rows stored with
        # their own id do not move it: after copying the local spools it began at 1 again,
        # and no new spool could be saved until it had passed the copied ones.
        if not isinstance(database, PostgresqlDatabase):
            return
        tableName = '"' + SpoolModel._meta.table_name + '"'
        idColumn = SpoolModel._meta.primary_key.column_name
        # The condition keeps it off a sequence that is fine, which another OctoPrint may
        # be using right now.
        database.execute_sql(
            "SELECT setval(ids.sequence, ids.highest) FROM ("
            "SELECT pg_get_serial_sequence(%s, %s)::regclass AS sequence, "
            '(SELECT MAX("' + idColumn + '") FROM ' + tableName + ") AS highest"
            ") AS ids "
            "WHERE ids.highest > COALESCE(pg_sequence_last_value(ids.sequence), 0)",
            (tableName, idColumn),
        )

    def _storeErrorMessage(self, type, title, message, sendErrorPopUp):
        # store current error message
        self._currentErrorMessageDict = {
            "type": type,
            "title": title,
            "message": message,
        }
        # send to client, if needed
        if sendErrorPopUp:
            self._passMessageToClient(type, title, message)

    ##################################################################### public functions
    @staticmethod
    def buildDefaultDatabaseFileLocation(pluginDataBaseFolder):
        """Return the default path of the local database file."""
        databaseFileLocation = os.path.join(pluginDataBaseFolder, DATABASE_FILE_NAME)
        return databaseFileLocation

    def initDatabase(self, databaseSettings, sendMessageToClient):
        """Open the database and create or upgrade its schema.

        Args:
            databaseSettings: Connection settings.
            sendMessageToClient: Callback that shows messages in the UI.
        """

        self._logger.info("Init DatabaseManager")
        self._currentErrorMessageDict = None
        self._passMessageToClient = sendMessageToClient
        self._databaseSettings = databaseSettings

        databaseFileLocation = DatabaseManager.buildDefaultDatabaseFileLocation(
            databaseSettings.baseFolder
        )
        self._databaseSettings.fileLocation = databaseFileLocation
        existsDatabaseFile = str(os.path.exists(self._databaseSettings.fileLocation))
        self._logger.info(
            "Databasefile '"
            + self._databaseSettings.fileLocation
            + "' exists: "
            + existsDatabaseFile
        )

        if not existsDatabaseFile:
            self._createDatabase(FORCE_CREATE_TABLES)
            self.closeDatabase()

        import logging

        logger = logging.getLogger("peewee")
        # we need only the single logger without parent
        logger.parent = None
        # logger.addHandler(logging.StreamHandler())
        # activate SQL logging on PEEWEE side and on PLUGIN side
        # logger.setLevel(logging.DEBUG)
        # self._sqlLogger.setLevel(logging.DEBUG)
        self.showSQLLogging(self.sqlLoggingEnabled)

        # Only the own handler is replaced: other plugins log through peewee's logger as
        # well.
        for handler in list(logger.handlers):
            if isinstance(handler, WrappedLoggingHandler):
                logger.removeHandler(handler)
        logger.addHandler(WrappedLoggingHandler(self._sqlLogger))

        self._tablesExist = False
        self._isCheckPending = True
        if self.connectoToDatabase(sendErrorPopUp=False):
            self.closeDatabase()

        return self._currentErrorMessageDict

    def _checkDatabase(self):
        # Creates or upgrades the tables of the database in use, on the first connection
        # to it: usually at the start, but the server may not be up by then. Only once,
        # also if it fails: a missing right does not turn up from one call to the next.
        self._isCheckPending = False
        try:
            self._createDatabase(FORCE_CREATE_TABLES)
            self._tablesExist = True
            self._advanceIdSequence(self._database)
        except Exception:
            # E.g. a user without the right to create tables. OctoPrint disables a plugin
            # that fails at its start, and with it the settings that could name another
            # database.
            self._logger.exception("Could not prepare the database")

    def createMissingTables(self, databaseSettings):
        """Create the plugin's tables in a database that has none of them yet."""
        # For a database that gets selected in the settings: without its tables nothing
        # could be stored in it until the next start. Never drops or changes a table that
        # is there, another OctoPrint may be using it. An error is only logged: the
        # settings are saved, whether or not the database can be reached right now.
        self._tablesExist = False
        try:
            with self._separateDatabase(databaseSettings, limitWaiting=True) as database:
                if not any(self._tableExists(database, model) for model in MODELS):
                    self._logger.info("Creating the tables of the selected database")
                    self._createTables(database)
                self._tablesExist = True
                self._advanceIdSequence(database)
        except Exception as e:
            self._logger.error("Could not check the tables of the selected database")
            self._logger.exception(e)

    def assignNewDatabaseSettings(self, databaseSettings):
        """Use new database settings; they apply on the next connect."""
        # For a change of the configured database (settings saved) only. Work on another
        # database goes through _separateDatabase() instead: the active settings apply to
        # every request of this instance at once.
        # A server that does not answer may be the reason for the change, so the wait for
        # a booking that is under way has an end.
        isLocked = self._databaseChangeLock.acquire(timeout=LONGEST_BOOKING)
        self._databaseSettings = databaseSettings
        self._isCheckPending = not self._tablesExist
        if isLocked:
            self._databaseChangeLock.release()

    @contextlib.contextmanager
    def keepDatabase(self):
        """Keep the database in use; other settings wait for the end of the block.

        For a spool that is read, checked and saved again. If the database changed in
        between, it would be saved over the spool with the same id in the other one.
        """
        with self._databaseChangeLock:
            yield

    def getDatabaseSettings(self):
        """Return a copy of the database settings, or None."""
        # Return a shallow COPY, not the live object. Callers change it to describe
        # another database (e.g. useExternal for an export), and on the live object that
        # change switched the active database in place for every request, until the next
        # restart. DatabaseSettings holds only flat attributes, so copy.copy is
        # sufficient.
        if self._databaseSettings is None:
            return None
        return copy.copy(self._databaseSettings)

    def getLocalDatabaseSettings(self):
        """Return a copy of the settings pointing to the local SQLite database."""
        # The local SQLite file, whichever database is active - as a copy.
        localSettings = copy.copy(self._databaseSettings)
        localSettings.type = "sqlite"
        localSettings.useExternal = False
        return localSettings

    def isActiveDatabase(self, databaseSettings):
        """Return whether the settings point to the database in use."""
        return self._connectionSignature(databaseSettings) == self._connectionSignature(
            self._databaseSettings
        )

    def activeDatabaseAddress(self):
        """Return kind and place of the database in use as a list, without the login."""
        return list(self._connectionSignature(self._databaseSettings)[:4])

    def isReachable(self):
        """Return whether the database in use answers, without telling the user."""
        try:
            with self._separateDatabase(self._databaseSettings, limitWaiting=True):
                return True
        except Exception as e:
            self._logger.debug("The database cannot be reached: " + str(e))
            return False

    def isActiveDatabaseReady(self, databaseSettings):
        """Return whether the settings point to the database in use, and it has tables."""
        return self._tablesExist and self.isActiveDatabase(databaseSettings)

    def testDatabaseConnection(self, databaseSettings=None):
        """Try to connect with the given settings and return any error."""
        if databaseSettings is not None:
            # Candidate settings get a throwaway connection of their own. Switching
            # self._databaseSettings for the test sent every request running in the
            # meantime to the candidate database.
            database = None
            try:
                database = self._buildDatabaseConnection(databaseSettings)
                database.connect()
                return None
            except Exception as e:
                self._logger.exception("testDatabaseConnection")
                self._storeErrorMessage(
                    "error",
                    N_("connection problem"),
                    ErrorMessages.classifyConnectionError(e),
                    True,
                )
                return self.getCurrentErrorMessageDict()
            finally:
                try:
                    if database is not None:
                        database.close()
                except Exception:
                    pass  # ignore close exception

        result = None
        try:
            successful = self.connectoToDatabase()
            if not successful:
                result = self.getCurrentErrorMessageDict()
        finally:
            try:
                self.closeDatabase()
            except Exception:
                pass  # do nothing

        return result

    def getCurrentErrorMessageDict(self):
        """Return the current database error message, or None."""
        return self._currentErrorMessageDict

    # connect to the current database
    def connectoToDatabase(self, withMetaCheck=False, sendErrorPopUp=True):
        """Connect to the database, optionally checking its metadata.

        Returns:
            Whether the connection succeeded.
        """
        # reset current errorDict
        self._currentErrorMessageDict = None

        # build connection
        try:
            if self.sqlLoggingEnabled:
                self._logger.info("Database connection with...")
                self._logger.info(self._databaseSettings)
            database = self._getOrBuildBoundDatabase()

            # connect to Database
            if (
                not self._isConnected
                and not database.is_closed()
                and not database.in_transaction()
            ):
                # This thread still holds a connection nobody accounted for - opened by
                # autoconnect after a close, or left open by a missing close. It may have
                # been idle for hours, so start fresh instead of handing it out again.
                database.close()
            # a nested connect in the same thread keeps the connection it already has
            database.connect(reuse_if_open=True)
            if self.sqlLoggingEnabled:
                self._logger.info("Database connection successful")
            self._isConnected = True
        except Exception as e:
            # _currentErrorMessageDict is shown to the user (as a popup) and appended to
            # several API error bodies, so the raw driver text - host, port, user,
            # internals - must not go in. The full exception is in the log.
            errorMessage = ErrorMessages.classifyConnectionError(e)
            self._logger.exception("connectoToDatabase")
            self.closeDatabase()
            # type, title, message
            self._storeErrorMessage(
                "error", N_("connection problem"), errorMessage, sendErrorPopUp
            )
            return False
        if self._isCheckPending:
            self._checkDatabase()
        return self._isConnected

    def closeDatabase(
        self,
    ):
        """Close the database connection."""
        self._currentErrorMessageDict = None
        try:
            # closes the calling thread's connection only - peewee keeps one per thread
            self._database.close()
            pass
        except Exception:
            pass  ## ignore close exception
        self._isConnected = False

    def isConnected(self):
        """Return whether the database is connected."""
        return self._isConnected

    def isSchemeUpgradeNeeded(self):
        """Return whether the database schema needs an upgrade."""
        return self._schemeUpgradeNeeded

    # re-reads the scheme version from the database; the startup check goes stale
    # when the (external) database is replaced at runtime, e.g. after a dump restore
    def recheckSchemeUpgradeNeeded(self, withReusedConnection=False):
        """Read the schema version again and update the upgrade flag."""

        def databaseCallMethode():
            schemeVersionFromDatabase = int(
                str(
                    PluginMetaDataModel.get(
                        PluginMetaDataModel.key
                        == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
                    ).value
                )
            )
            self._schemeUpgradeNeeded = (
                schemeVersionFromDatabase < CURRENT_DATABASE_SCHEME_VERSION
            )
            return self._schemeUpgradeNeeded

        try:
            if withReusedConnection:
                return databaseCallMethode()
            self.connectoToDatabase(sendErrorPopUp=False)
            try:
                return databaseCallMethode()
            finally:
                self.closeDatabase()
        except Exception:
            # keep the last known state, e.g. when the database is not reachable at all
            return self._schemeUpgradeNeeded

    def showSQLLogging(self, enabled):
        """Switch the logging of peewee's SQL statements on or off."""
        import logging

        logger = logging.getLogger("peewee")

        if enabled:
            logger.setLevel(logging.DEBUG)
            self._sqlLogger.setLevel(logging.DEBUG)
        else:
            logger.setLevel(logging.ERROR)
            self._sqlLogger.setLevel(logging.ERROR)

    def backupDatabaseFile(self, databaseSettings=None):
        """Copy the local database file to the backup folder; not for external ones."""
        # Backs up the local SQLite file the settings point at (default: the active
        # database). Scheme version and copy go straight to the file, so it works for a
        # database other than the active one as well, without a connection through the
        # models' binding.
        if databaseSettings is None:
            databaseSettings = self._databaseSettings

        if databaseSettings.useExternal:
            self._logger.info(
                "No database backup needed, because we are using an external database."
            )
        else:
            if os.path.exists(databaseSettings.fileLocation):
                self._logger.info("Starting database backup")
                now = datetime.datetime.now()
                currentDate = now.strftime("%Y%m%d-%H%M")
                currentSchemeVersion = "unknown"
                try:
                    with self._separateDatabase(databaseSettings) as database:
                        currentSchemeVersion = str(self._readSchemeVersion(database))
                except Exception as e:
                    self._logger.exception(
                        "Could not read databasescheme version:" + str(e)
                    )

                backupDatabaseFilePath = (
                    databaseSettings.fileLocation[0:-3]
                    + "-backup-V"
                    + currentSchemeVersion
                    + "-"
                    + currentDate
                    + ".db"
                )
                # Changed since the backup of this minute: that one stays as well.
                if os.path.exists(backupDatabaseFilePath) and (
                    os.path.getmtime(databaseSettings.fileLocation)
                    > os.path.getmtime(backupDatabaseFilePath)
                ):
                    folder, fileName = os.path.split(backupDatabaseFilePath)
                    backupDatabaseFilePath = os.path.join(
                        folder, FileNames.unusedFileName(folder, fileName)
                    )
                if not os.path.exists(backupDatabaseFilePath):
                    try:
                        self._copySQLiteFile(
                            databaseSettings.fileLocation, backupDatabaseFilePath
                        )
                    except Exception:
                        # Half a copy must not pass for the backup of this minute.
                        if os.path.exists(backupDatabaseFilePath):
                            os.remove(backupDatabaseFilePath)
                        raise
                    self._logger.info(
                        "Backup of spoolmanager database created '"
                        + backupDatabaseFilePath
                        + "'"
                    )
                else:
                    self._logger.warning(
                        "Backup of spoolmanager database ('"
                        + backupDatabaseFilePath
                        + "') is already present. No backup created."
                    )
                return backupDatabaseFilePath
            else:
                self._logger.info(
                    "No database backup needed, because there is no databasefile '"
                    + str(databaseSettings.fileLocation)
                    + "'"
                )

        return None

    def readLocalDatabaseSnapshot(self):
        """Return a consistent copy of the local database file, or None."""
        # The local SQLite file's content, taken through the backup API (see
        # _copySQLiteFile) - streamed as the live file, a download could come out torn.
        # None when there is no local database file.
        fileLocation = self._databaseSettings.fileLocation
        if not os.path.exists(fileLocation):
            return None
        snapshotFile = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        snapshotFile.close()
        try:
            self._copySQLiteFile(fileLocation, snapshotFile.name)
            with open(snapshotFile.name, "rb") as snapshot:
                return snapshot.read()
        finally:
            os.remove(snapshotFile.name)

    def _writeLocalDatabase(self, snapshot):
        # Puts back what readLocalDatabaseSnapshot() returned.
        snapshotFile = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        try:
            with snapshotFile:
                snapshotFile.write(snapshot)
            self._copySQLiteFile(snapshotFile.name, self._databaseSettings.fileLocation)
        finally:
            os.remove(snapshotFile.name)

    def reCreateDatabase(self, databaseSettings=None):
        """Drop all tables and create them again.

        Returns:
            The number of spools that were deleted.
        """
        # Drops and recreates all tables of the database the settings point at (default:
        # the active one), over a connection of its own - see _separateDatabase(). Raises
        # when that database cannot be reached.
        self._currentErrorMessageDict = None
        if databaseSettings is None:
            databaseSettings = self._databaseSettings
        self._logger.info("ReCreating Database")
        self._logger.info(databaseSettings)

        with self._separateDatabase(databaseSettings) as database:
            spoolCount = self._countSpools(database)
            self._createDatabaseTables(database)
        return spoolCount

    @staticmethod
    def _countSpools(database):
        # Spools and templates; none in a database without the plugin's tables.
        if not DatabaseManager._tableExists(database, SpoolModel):
            return 0
        return SpoolModel.select().bind(database).count()

    @staticmethod
    def _insertSpool(database, fieldData):
        # PostgreSQL has no text with NUL characters: one of them stopped a whole copy
        fieldData = {
            name: value.replace("\x00", "") if isinstance(value, str) else value
            for name, value in fieldData.items()
        }
        DatabaseManager._insertRow(database, SpoolModel, fieldData)

    def insertSpools(self, spoolModels, databaseSettings, onProgress=None, replace=False):
        """Insert spools under new ids into the given database.

        With ``replace`` all spools that are there go first.
        """
        # Stores new spools in the database the settings point at, over a connection of
        # its own and in one transaction - all of them or, on an error, none. Raises on
        # failure. Each insert is what save() does for a new spool; save() itself would go
        # through the models' process-wide binding, i.e. to the active database.
        primaryKeyName = SpoolModel._meta.primary_key.name
        with self._separateDatabase(databaseSettings) as database:
            with database.atomic():
                if replace:
                    SpoolModel.delete().bind(database).execute()
                for index, spoolModel in enumerate(spoolModels):
                    fieldData = dict(spoolModel.__data__)
                    fieldData.pop(primaryKeyName, None)
                    self._insertSpool(database, fieldData)
                    if onProgress is not None:
                        onProgress(index + 1)
        return len(spoolModels)

    def copySpoolData(self, databaseSettings=None):
        """Copy all local spools into an external database that has no spools yet."""
        # Copies all spools of the local SQLite file into the external database the
        # settings describe (default: the active settings' external database). They keep
        # their ids, which printed QR codes, written tags and the selected spools refer
        # to, so they cannot be added to other spools. A database with spools is refused:
        # replacing them would take them from every other OctoPrint using it, and they
        # would be gone if the copy failed.
        #
        # Both sides get a connection of their own: this used to switch the active
        # settings twice - to the local file for reading, to the external database for
        # writing - and without an argument it rewrote the live settings object in place.
        loadResult = False
        copySpoolCount = 0

        externalSettings = copy.copy(
            databaseSettings if databaseSettings is not None else self._databaseSettings
        )
        externalSettings.useExternal = True

        allSpoolDicts = None
        try:
            with self._separateDatabase(self.getLocalDatabaseSettings()) as localDatabase:
                allSpoolDicts = [
                    model_to_dict(spool)
                    for spool in SpoolModel.select().bind(localDatabase)
                ]
        except Exception as e:
            self._logger.error("Connecting to local database not possible")
            self._logger.exception(e)

        if allSpoolDicts is not None:
            try:
                with self._separateDatabase(externalSettings) as externalDatabase:
                    externalSpoolCount = self._countSpools(externalDatabase)
                    if externalSpoolCount > 0:
                        self._logger.warning(
                            "Nothing copied: the external database already holds %s "
                            "spool(s) or template(s)",
                            externalSpoolCount,
                        )
                        return {"success": False, "copySpoolCount": 0}
                    self._createDatabaseTables(externalDatabase)
                    with externalDatabase.atomic():
                        for spoolJson in allSpoolDicts:
                            self._insertSpool(externalDatabase, spoolJson)
                        self._advanceIdSequence(externalDatabase)
                copySpoolCount = len(allSpoolDicts)
                loadResult = True
            except Exception as e:
                self._logger.error("Connecting to external database not possible")
                self._logger.exception(e)

        return {"success": loadResult, "copySpoolCount": copySpoolCount}

    ##################################################################### ALL IMPORTS
    @contextlib.contextmanager
    def exclusiveImport(self):
        """Hold off other imports; yields whether this one may run."""
        # A restore that fails puts the previous database back, and with it would undo
        # another import that ran meanwhile.
        isFree = self._importLock.acquire(blocking=False)
        try:
            yield isFree
        finally:
            if isFree:
                self._importLock.release()

    ########################################################## SQLITE .db RESTORE / IMPORT
    def _validateUploadedSQLiteFile(self, uploadedDbPath):
        # Returns (isValid, errorMessage). A valid file is a readable SQLite database that
        # contains the spo_spoolmodel table (i.e. actually a SpoolManager database, not
        # some random .db).
        try:
            connection = sqlite3.connect(uploadedDbPath)
            try:
                cursor = connection.cursor()
                if cursor.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise sqlite3.DatabaseError("quick_check failed")
                cursor.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND "
                    "name='spo_spoolmodel';"
                )
                if cursor.fetchone() is None:
                    return (
                        False,
                        "The uploaded .db file is not a SpoolManager database (table "
                        "'spo_spoolmodel' is missing).",
                    )
                # Without a version all tables would be made new, i.e. empty.
                row = None
                if self._hasMetaDataTable(cursor):
                    row = cursor.execute(
                        "SELECT value FROM spo_pluginmetadatamodel WHERE key = ?",
                        (PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION,),
                    ).fetchone()
                if row is None or re.match(r"^\d+$", str(row[0]).strip()) is None:
                    return (
                        False,
                        "The uploaded .db file has no database scheme version.",
                    )
                if int(row[0]) > CURRENT_DATABASE_SCHEME_VERSION:
                    return (
                        False,
                        "The uploaded .db file has database scheme version "
                        + str(int(row[0]))
                        + ", which is newer than this plugin supports ("
                        + str(CURRENT_DATABASE_SCHEME_VERSION)
                        + "). Please update the plugin first.",
                    )
                columns = {
                    name
                    for (name,) in cursor.execute(
                        "SELECT name FROM pragma_table_info('spo_spoolmodel')"
                    )
                }
                if int(row[0]) == CURRENT_DATABASE_SCHEME_VERSION and not (
                    set(SpoolModel._meta.columns) <= columns
                ):
                    return (
                        False,
                        "The uploaded .db file is not a SpoolManager database (columns "
                        "are missing).",
                    )
            finally:
                connection.close()
        except Exception:
            # str(e) of a sqlite3/OS error names the uploaded temp file path
            self._logger.exception("_validateUploadedSQLiteFile")
            return (
                False,
                "The uploaded file is not a valid SQLite database.",
            )
        return (True, None)

    @staticmethod
    def _hasMetaDataTable(cursor):
        return (
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND "
                "name='spo_pluginmetadatamodel';"
            ).fetchone()
            is not None
        )

    def _readSpoolDictsFromSQLiteFile(self, uploadedDbPath):
        # Reads all spool rows from an uploaded SpoolManager .db as a list of dicts
        # (column -> value), using a raw sqlite3 connection so we don't have to rebind
        # peewee models to a foreign file.
        connection = sqlite3.connect(uploadedDbPath)
        try:
            connection.row_factory = sqlite3.Row
            cursor = connection.cursor()
            cursor.execute("SELECT * FROM spo_spoolmodel;")
            rows = cursor.fetchall()
            return [dict(row) for row in rows]
        finally:
            connection.close()

    # Restores the active LOCAL SQLite database from an uploaded .db file.
    #   mode == replace : the uploaded file becomes the new database file (whole-file
    #       swap),
    #                     then we reconnect and re-check the scheme version (auto-upgrade
    #                     path).
    #   mode == append  : spool rows from the uploaded file are inserted into the current
    #       database.
    # Only valid for the internal SQLite database (never touches an external DB).
    def restoreFromSQLiteFile(self, uploadedDbPath, mode):
        """Replace the local spools with those of an uploaded SQLite file.

        Returns:
            A dict with ``success``, ``importedSpoolCount`` and ``errorMessage``.
        """
        with self.exclusiveImport() as isFree:
            if not isFree:
                return {
                    "success": False,
                    "importedSpoolCount": 0,
                    "errorMessage": ErrorMessages.IMPORT_RUNNING,
                }
            return self._restoreFromSQLiteFile(uploadedDbPath, mode)

    def _restoreFromSQLiteFile(self, uploadedDbPath, mode):
        result = {"success": False, "importedSpoolCount": 0, "errorMessage": None}

        if self._databaseSettings is None or self._databaseSettings.useExternal:
            result["errorMessage"] = (
                "A .db restore is only available for the local SQLite database."
            )
            return result

        isValid, validationError = self._validateUploadedSQLiteFile(uploadedDbPath)
        if not isValid:
            result["errorMessage"] = validationError
            return result

        targetFileLocation = self._databaseSettings.fileLocation

        try:
            if mode == "replace":
                # count the spools we are about to import (for the result message)
                importedSpools = self._readSpoolDictsFromSQLiteFile(uploadedDbPath)
                # whole-database swap through SQLite's backup API (see _copySQLiteFile):
                # it waits for other connections' transactions instead of copying
                # underneath them
                self.closeDatabase()
                previousDatabase = self.readLocalDatabaseSnapshot()
                try:
                    self._copySQLiteFile(uploadedDbPath, targetFileLocation)
                    # reconnect and ACTUALLY run the local auto-upgrade: an older uploaded
                    # .db (e.g. scheme 7) must be migrated to the current scheme now,
                    # otherwise the UI shows the "outdated scheme" hint with no upgrade
                    # button available for the internal database.
                    # _createOrUpgradeSchemeIfNecessary performs the real migration for
                    # local SQLite (recheckSchemeUpgradeNeeded only sets a flag, it does
                    # NOT migrate).
                    self.connectoToDatabase(sendErrorPopUp=False)
                    self._createOrUpgradeSchemeIfNecessary()
                    self.closeDatabase()
                    # a failed migration is only logged there
                    schemeVersion = self.readSchemeVersion(
                        self.getLocalDatabaseSettings()
                    )
                    if schemeVersion != CURRENT_DATABASE_SCHEME_VERSION:
                        raise RuntimeError(
                            "The scheme upgrade of the uploaded file failed"
                        )
                except Exception:
                    self.closeDatabase()
                    if previousDatabase is not None:
                        self._writeLocalDatabase(previousDatabase)
                    raise
                finally:
                    self._schemeUpgradeNeeded = self.recheckSchemeUpgradeNeeded()
                    self.closeDatabase()
                result["importedSpoolCount"] = len(importedSpools)
                result["success"] = True
            elif mode == "append":
                importedSpools = self._readSpoolDictsFromSQLiteFile(uploadedDbPath)
                self.connectoToDatabase(sendErrorPopUp=False)
                try:
                    insertedCount = 0
                    with self._database.atomic():
                        for spoolDict in importedSpools:
                            # let the target database assign a fresh databaseId to avoid
                            # PK clashes
                            spoolDict.pop("databaseId", None)
                            SpoolModel.insert(spoolDict).execute()
                            insertedCount = insertedCount + 1
                    result["importedSpoolCount"] = insertedCount
                    result["success"] = True
                finally:
                    self.closeDatabase()
            else:
                result["errorMessage"] = "Invalid restore mode: " + str(mode)
        except Exception:
            self._logger.exception("restoreFromSQLiteFile")
            result["errorMessage"] = ErrorMessages.userFacingError(
                "restore the database from the uploaded file"
            )
            try:
                self.closeDatabase()
            except Exception:
                pass  # ignore close exception

        return result

    ########################################################### MYSQL DUMP EXPORT / IMPORT
    # The dump format is self-generated and fully parsed on import:
    # - first line is SQL_DUMP_MARKER
    # - SQL_DUMP_SPOOL_COUNT in the header tells whether the end is missing
    # - one INSERT per row on a single line (pymysql escaping produces no literal
    #   newlines)
    # - databaseId is always the first column (append-import relies on it)
    # Dump content is NEVER executed as SQL text: DDL statements are only recognized and
    # skipped (peewee drops/creates the tables), INSERT rows are parsed into plain values
    # and re-inserted with parameterized queries.
    SQL_DUMP_MARKER = "-- SpoolManager MySQL dump"
    SQL_DUMP_SPOOL_COUNT = "-- spoolCount: "

    def _isExternalMySQL(self):
        return (
            self._databaseSettings is not None
            and self._databaseSettings.useExternal
            and "mysql" == self._databaseSettings.type
        )

    def _assertSafeSQLIdentifier(self, identifier):
        # last line of defense before an identifier is concatenated into raw SQL
        if re.match(r"^[A-Za-z0-9_]+$", str(identifier)) is None:
            raise ValueError("Unsafe SQL identifier: '" + str(identifier) + "'")
        return identifier

    # builds the dump text, requires an already open MySQL connection (caller handles
    # connect/close)
    def _generateMySQLDumpText(self):

        # raw pymysql connection, needed for proper SQL value escaping
        rawConnection = self._database.connection()

        schemeVersion = str(CURRENT_DATABASE_SCHEME_VERSION)
        pluginVersion = "unknown"
        try:
            schemeVersion = str(
                PluginMetaDataModel.get(
                    PluginMetaDataModel.key
                    == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
                ).value
            )
        except Exception:
            self._logger.warning(
                "Could not read the database scheme version for the dump header, using "
                "default."
            )
        try:
            pluginVersion = str(
                PluginMetaDataModel.get(
                    PluginMetaDataModel.key == PluginMetaDataModel.KEY_PLUGIN_VERSION
                ).value
            )
        except DoesNotExist:
            # the plugin never writes this metadata key, so it being absent is the normal
            # case
            pass
        except Exception:
            self._logger.warning(
                "Could not read the plugin version for the dump header, using default."
            )

        now = datetime.datetime.now()
        dumpLines = [
            self.SQL_DUMP_MARKER,
            "-- pluginVersion: " + pluginVersion,
            "-- schemeVersion: " + schemeVersion,
            "-- database: " + str(self._databaseSettings.name),
            "-- exportDate: " + now.strftime("%Y-%m-%d %H:%M:%S"),
        ]
        spoolCountIndex = len(dumpLines)
        dumpLines += [
            "",
            "SET NAMES utf8mb4;",
            "",
        ]

        for model in MODELS:
            tableName = self._assertSafeSQLIdentifier(model._meta.table_name)

            dumpLines.append("DROP TABLE IF EXISTS `" + tableName + "`;")

            cursor = self._database.execute_sql("SHOW CREATE TABLE `" + tableName + "`")
            createTableStatement = cursor.fetchone()[1]
            dumpLines.append(createTableStatement + ";")
            dumpLines.append("")

            cursor = self._database.execute_sql("SHOW COLUMNS FROM `" + tableName + "`")
            columnNames = [
                self._assertSafeSQLIdentifier(column[0]) for column in cursor.fetchall()
            ]
            # make sure databaseId is the first column, the append-import relies on it
            if "databaseId" in columnNames:
                columnNames.remove("databaseId")
                columnNames.insert(0, "databaseId")
            columnList = ", ".join(["`" + columnName + "`" for columnName in columnNames])

            cursor = self._database.execute_sql(
                "SELECT " + columnList + " FROM `" + tableName + "`"
            )
            rows = cursor.fetchall()
            if model == SpoolModel:
                dumpLines.insert(
                    spoolCountIndex, self.SQL_DUMP_SPOOL_COUNT + str(len(rows))
                )
            for row in rows:
                valueList = ", ".join([rawConnection.escape(value) for value in row])
                dumpLines.append(
                    "INSERT INTO `"
                    + tableName
                    + "` ("
                    + columnList
                    + ") VALUES ("
                    + valueList
                    + ");"
                )
            dumpLines.append("")

        return "\n".join(dumpLines)

    def exportMySQLDatabaseDump(self):
        """Return a dump of the external MySQL database, if one is in use."""

        if not self._isExternalMySQL():
            return {
                "success": False,
                "dump": None,
                "errorMessage": "Database dump export is only supported for external "
                "MySQL databases.",
            }

        try:
            connected = self.connectoToDatabase(sendErrorPopUp=False)
            if not connected:
                # _currentErrorMessageDict["message"] is already classified by
                # connectoToDatabase, so appending it carries no connection details.
                errorMessage = "Could not connect to the external MySQL database."
                if self._currentErrorMessageDict is not None:
                    errorMessage = (
                        errorMessage
                        + " "
                        + str(self._currentErrorMessageDict.get("message", ""))
                    )
                return {"success": False, "dump": None, "errorMessage": errorMessage}

            return {
                "success": True,
                "dump": self._generateMySQLDumpText(),
                "errorMessage": None,
            }
        except Exception:
            self._logger.exception("exportMySQLDatabaseDump")
            return {
                "success": False,
                "dump": None,
                "errorMessage": ErrorMessages.userFacingError("export the database dump"),
            }
        finally:
            self.closeDatabase()

    def createLocalDatabaseBackup(self):
        """Back up the local SQLite database file.

        Returns:
            A dict with ``success``, ``backupFilePath`` and ``errorMessage``.
        """
        # creates a .db file copy of the local SQLite database WITHOUT migrating it.
        # Used by the local scheme-upgrade flow so the frontend can download the backup
        # BEFORE the migration runs (mirrors the external dump-download-first behaviour).
        result = {"success": False, "backupFilePath": None, "errorMessage": None}
        if self._databaseSettings is None or self._databaseSettings.useExternal:
            result["errorMessage"] = (
                "A database file backup is only available for the local SQLite database."
            )
            return result
        try:
            # connect so backupDatabaseFile() can read the current scheme version for the
            # file name
            self.connectoToDatabase(sendErrorPopUp=False)
            backupFilePath = self.backupDatabaseFile()
            if backupFilePath is None:
                result["errorMessage"] = (
                    "Could not create the database file backup (no database file found)."
                )
                return result
            result["backupFilePath"] = backupFilePath
            result["success"] = True
        except Exception:
            self._logger.exception("createLocalDatabaseBackup")
            result["errorMessage"] = ErrorMessages.userFacingError(
                "create the database backup"
            )
        finally:
            self.closeDatabase()
        return result

    def upgradeExternalDatabaseScheme(self, createBackupFile=True, useExternal=None):
        """Upgrade the schema of the local or external database on user request.

        An external database needs a dump backup first; a local one a file copy.
        """
        # user-triggered scheme upgrade (Settings dialog). Local SQLite databases are
        # normally upgraded automatically during plugin startup, but the auto-upgrade can
        # be skipped (e.g. the database file was restored/replaced at an old scheme
        # version). This button lets the user re-trigger the upgrade for both local SQLite
        # and external databases.
        #  - external: a dump backup is mandatory (already downloaded by the frontend when
        #    createBackupFile=False, otherwise written to the plugin data folder here)
        #  - local: a .db file copy is downloaded by the frontend first
        #    (createBackupFile=False); createBackupFile=True only as a fallback writes the
        #    copy here
        # Always upgrades the database in use. `useExternal` is the database the caller
        # means - the Storage tab's selection, saved or not - and the upgrade is refused
        # when that is the other one. Without it the frontend's local selection upgraded
        # the active external database, with only the local .db file downloaded as its
        # backup, and reported success while the local database stayed outdated.
        result = {
            "success": False,
            "fromVersion": None,
            "toVersion": CURRENT_DATABASE_SCHEME_VERSION,
            "backupFilePath": None,
            "errorMessage": None,
        }

        if self._databaseSettings is None:
            result["errorMessage"] = "No database settings available."
            return result

        activeUseExternal = bool(self._databaseSettings.useExternal)
        if useExternal is not None and bool(useExternal) != activeUseExternal:
            result["errorMessage"] = (
                "Only the database in use can be upgraded, and that is the "
                + ("external" if activeUseExternal else "local")
                + " database. Save the storage settings first, then upgrade."
            )
            return result

        useExternal = activeUseExternal

        try:
            connected = self.connectoToDatabase(sendErrorPopUp=False)
            if not connected:
                errorMessage = (
                    "Could not connect to the external database."
                    if useExternal
                    else "Could not connect to the local database."
                )
                if self._currentErrorMessageDict is not None:
                    # already classified by connectoToDatabase
                    errorMessage = (
                        errorMessage
                        + " "
                        + str(self._currentErrorMessageDict.get("message", ""))
                    )
                result["errorMessage"] = errorMessage
                return result

            try:
                currentSchemeVersion = int(
                    PluginMetaDataModel.get(
                        PluginMetaDataModel.key
                        == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
                    ).value
                )
            except Exception:
                self._logger.exception("Could not read the database scheme version")
                result["errorMessage"] = ErrorMessages.userFacingError(
                    "read the database scheme version"
                )
                return result

            result["fromVersion"] = currentSchemeVersion

            if currentSchemeVersion == CURRENT_DATABASE_SCHEME_VERSION:
                result["success"] = True
                return result
            if currentSchemeVersion > CURRENT_DATABASE_SCHEME_VERSION:
                result["errorMessage"] = (
                    "Database scheme version "
                    + str(currentSchemeVersion)
                    + " is newer than this plugin supports ("
                    + str(CURRENT_DATABASE_SCHEME_VERSION)
                    + "). Please update the plugin instead."
                )
                return result
            if useExternal and currentSchemeVersion < 7:
                # the legacy migrations (1..7) use SQLite-specific scripts and can't run
                # against external databases
                result["errorMessage"] = (
                    "Upgrades from scheme version "
                    + str(currentSchemeVersion)
                    + " are not supported for external databases. Please migrate "
                    "manually via SQL console."
                )
                return result

            # mandatory backup, the upgrade is aborted if it fails
            if useExternal:
                if not self._isExternalMySQL():
                    result["errorMessage"] = (
                        "No dump backup is available for this database type. "
                        "Please create a backup manually (e.g. pg_dump) and migrate via "
                        "SQL console."
                    )
                    return result
                if createBackupFile:
                    try:
                        dumpText = self._generateMySQLDumpText()
                        now = datetime.datetime.now()
                        backupFileName = (
                            "spoolmanager_external_backup-V"
                            + str(currentSchemeVersion)
                            + "-"
                            + now.strftime("%Y%m%d-%H%M")
                            + ".sql"
                        )
                        backupFilePath = os.path.join(
                            self._databaseSettings.baseFolder, backupFileName
                        )
                        with open(backupFilePath, "w") as backupFile:
                            backupFile.write(dumpText)
                        result["backupFilePath"] = backupFilePath
                        self._logger.info(
                            "Created external database backup dump '"
                            + backupFilePath
                            + "'"
                        )
                    except Exception:
                        self._logger.exception(
                            "Could not create the backup dump, scheme upgrade aborted"
                        )
                        result["errorMessage"] = ErrorMessages.userFacingError(
                            "create the backup dump",
                            "The scheme upgrade was aborted.",
                        )
                        return result
                else:
                    self._logger.info(
                        "Backup dump was already downloaded by the frontend, skipping "
                        "backup file creation."
                    )
            else:
                # local SQLite: the .db file backup is downloaded by the frontend BEFORE
                # the upgrade (createBackupFile=False). Only create it here as a fallback
                # when that did not happen.
                if createBackupFile:
                    try:
                        backupFilePath = self.backupDatabaseFile()
                        result["backupFilePath"] = backupFilePath
                    except Exception:
                        self._logger.exception(
                            "Could not create the database file backup, scheme upgrade "
                            "aborted"
                        )
                        result["errorMessage"] = ErrorMessages.userFacingError(
                            "create the database file backup",
                            "The scheme upgrade was aborted.",
                        )
                        return result
                else:
                    self._logger.info(
                        "Database file backup was already downloaded by the frontend, "
                        "skipping backup file creation."
                    )

            databaseKind = "external" if useExternal else "local"
            self._logger.info(
                "Upgrading "
                + databaseKind
                + " database scheme from '"
                + str(currentSchemeVersion)
                + "' to '"
                + str(CURRENT_DATABASE_SCHEME_VERSION)
                + "'"
            )
            self._upgradeDatabase(currentSchemeVersion, CURRENT_DATABASE_SCHEME_VERSION)
            self._logger.info(
                "..." + databaseKind + " database scheme successfully upgraded."
            )
            self._schemeUpgradeNeeded = False
            result["success"] = True
        except Exception:
            self._logger.exception("upgradeExternalDatabaseScheme")
            result["errorMessage"] = ErrorMessages.userFacingError(
                "upgrade the database scheme"
            )
        finally:
            self.closeDatabase()

        return result

    def importMySQLDatabaseDump(self, dumpText, importMode):
        """Take the rows of a dump into the external MySQL database, all or none.

        Returns:
            A dict with ``success``, ``executedStatementCount``, ``importedSpoolCount``
            and ``errorMessage``.
        """
        result = {
            "success": False,
            "executedStatementCount": 0,
            "importedSpoolCount": 0,
            "errorMessage": None,
        }
        with self.exclusiveImport() as isFree:
            if not isFree:
                result["errorMessage"] = ErrorMessages.IMPORT_RUNNING
                return result
            # A text within the dump has no line break of its own, they are escaped.
            return self._importMySQLDatabaseDump(
                dumpText.replace("\r\n", "\n"), importMode, result
            )

    def _importMySQLDatabaseDump(self, dumpText, importMode, result):

        if not self._isExternalMySQL():
            result["errorMessage"] = (
                "Database dump import is only supported for external MySQL databases."
            )
            return result

        # - validate the marker, only self-generated dumps are accepted (see comment above
        #   SQL_DUMP_MARKER)
        firstContentLine = None
        for line in dumpText.splitlines():
            if line.strip() != "":
                firstContentLine = line.strip()
                break
        if firstContentLine != self.SQL_DUMP_MARKER:
            result["errorMessage"] = (
                "Not a SpoolManager dump file. Only dumps exported by this plugin can be "
                "imported."
            )
            return result

        # - validate the database scheme version (there is no MySQL scheme-upgrade path)
        schemeVersionMatch = re.search(
            r"^-- schemeVersion: (\d+)$", dumpText, re.MULTILINE
        )
        if schemeVersionMatch is None:
            result["errorMessage"] = "Dump file has no schemeVersion header."
            return result
        dumpSchemeVersion = int(schemeVersionMatch.group(1))
        if dumpSchemeVersion != CURRENT_DATABASE_SCHEME_VERSION:
            result["errorMessage"] = (
                "Dump has database scheme version "
                + str(dumpSchemeVersion)
                + ", but the plugin requires version "
                + str(CURRENT_DATABASE_SCHEME_VERSION)
                + ". Export and import with matching plugin versions."
            )
            return result

        statements = self._splitSQLDumpStatements(dumpText)
        if len(statements) == 0:
            result["errorMessage"] = "Dump file contains no SQL statements."
            return result
        if not statements[-1].endswith(";"):
            result["errorMessage"] = "The dump file is incomplete. Export it again."
            return result

        # - parse and validate ALL statements before touching the database. DDL statements
        #   (DROP/CREATE) and SET NAMES are only recognized and skipped, INSERTs must
        #   fully parse into plain value literals - anything else aborts the import.
        allowedModelsByTableName = {model._meta.table_name: model for model in MODELS}
        parsedInsertRows = []  # entries: (model, columnNames, values)
        for index, statement in enumerate(statements):
            if self._isIgnoredDumpStatement(statement, allowedModelsByTableName):
                continue
            parsedInsert = self._parseInsertDumpStatement(
                statement, allowedModelsByTableName
            )
            if parsedInsert is None:
                result["errorMessage"] = (
                    "Statement #" + str(index + 1) + " is not allowed or malformed. "
                    "Only SET NAMES, DROP/CREATE/INSERT for the SpoolManager tables are "
                    "accepted."
                )
                return result
            parsedInsertRows.append(parsedInsert)

        # - dumps of older plugin versions do not tell how many spools they hold
        spoolCount = sum(model == SpoolModel for model, _, _ in parsedInsertRows)
        expectedSpoolCount = re.search(
            "^" + re.escape(self.SQL_DUMP_SPOOL_COUNT) + r"(\d+)$", dumpText, re.MULTILINE
        )
        if (
            expectedSpoolCount is not None
            and int(expectedSpoolCount.group(1)) != spoolCount
        ):
            result["errorMessage"] = "The dump file is incomplete. Export it again."
            return result
        if spoolCount == 0:
            result["errorMessage"] = "The dump file holds no spools."
            return result

        try:
            connected = self.connectoToDatabase(sendErrorPopUp=False)
            if not connected:
                errorMessage = "Could not connect to the external MySQL database."
                if self._currentErrorMessageDict is not None:
                    # already classified by connectoToDatabase
                    errorMessage = (
                        errorMessage
                        + " "
                        + str(self._currentErrorMessageDict.get("message", ""))
                    )
                result["errorMessage"] = errorMessage
                return result

            # Other OctoPrints may use this database with their version of the plugin.
            schemeError = self._schemeErrorForImport()
            if schemeError is not None:
                result["errorMessage"] = schemeError
                return result

            if "replace" == importMode:
                # Only the missing ones. MySQL commits a DROP or CREATE at once, so the
                # spools are deleted within the transaction of the inserts instead: if
                # one of them fails, they are still there.
                self._database.create_tables(MODELS)
                try:
                    with self._database.atomic():
                        for model in MODELS:
                            model.delete().execute()
                        # group the rows per model + column signature for insert_many
                        groupedRows = {}
                        for model, columnNames, values in parsedInsertRows:
                            groupedRows.setdefault(
                                (model, tuple(columnNames)), []
                            ).append(values)
                        for (model, columnNames), rows in groupedRows.items():
                            fields = [
                                model._meta.columns[columnName]
                                for columnName in columnNames
                            ]
                            for rowChunk in chunked(rows, 100):
                                model.insert_many(rowChunk, fields=fields).execute()
                            result["executedStatementCount"] = result[
                                "executedStatementCount"
                            ] + len(rows)
                            if model == SpoolModel:
                                result["importedSpoolCount"] = result[
                                    "importedSpoolCount"
                                ] + len(rows)
                        # safety net: the dump should contain the scheme-version row,
                        # recreate it if missing
                        schemeVersionQuery = PluginMetaDataModel.select().where(
                            PluginMetaDataModel.key
                            == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
                        )
                        if schemeVersionQuery.count() == 0:
                            PluginMetaDataModel.create(
                                key=PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION,
                                value=CURRENT_DATABASE_SCHEME_VERSION,
                            )
                except Exception:
                    # only counts are logged, row contents could include user data
                    self._logger.exception("importMySQLDatabaseDump: row import failed")
                    result["errorMessage"] = ErrorMessages.userFacingError(
                        "import the rows", "The spools are as before."
                    )
                    return result
            else:
                # append: only spool rows, without databaseId (first column) so that new
                # ids are generated
                spoolRows = [
                    (columnNames, values)
                    for model, columnNames, values in parsedInsertRows
                    if model == SpoolModel
                ]
                with self._database.atomic():
                    for columnNames, values in spoolRows:
                        fields = [
                            SpoolModel._meta.columns[columnName]
                            for columnName in columnNames[1:]
                        ]
                        SpoolModel.insert_many([values[1:]], fields=fields).execute()
                result["executedStatementCount"] = len(spoolRows)
                result["importedSpoolCount"] = len(spoolRows)

            result["success"] = True
            return result
        except Exception:
            self._logger.exception("importMySQLDatabaseDump")
            result["errorMessage"] = ErrorMessages.userFacingError(
                "import the database dump"
            )
            return result
        finally:
            self.closeDatabase()

    def _schemeErrorForImport(self):
        # Why the connected external database cannot take a dump, None if it can.
        if not PluginMetaDataModel.table_exists():
            return None
        row = PluginMetaDataModel.get_or_none(
            PluginMetaDataModel.key == PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION
        )
        if row is None or str(row.value) == str(CURRENT_DATABASE_SCHEME_VERSION):
            return None
        if str(row.value).isdigit() and int(row.value) > CURRENT_DATABASE_SCHEME_VERSION:
            return (
                "The external database has scheme version "
                + str(row.value)
                + ", newer than version "
                + str(CURRENT_DATABASE_SCHEME_VERSION)
                + " of this plugin. Update the plugin first."
            )
        return ErrorMessages.outdatedSchemeError(
            "import the spools",
            "external",
            row.value,
            CURRENT_DATABASE_SCHEME_VERSION,
            True,
        )

    def _splitSQLDumpStatements(self, dumpText):
        # line-based splitting is safe, because the self-generated dump never contains
        # a literal newline inside value literals (pymysql escaping). Other line
        # separators like U+2028 are not escaped, so splitlines() would cut a text.
        # A last statement without its semicolon is returned too: the file was cut off.
        statements = []
        currentLines = []
        for line in dumpText.split("\n"):
            strippedLine = line.strip()
            if len(currentLines) == 0 and (
                strippedLine == "" or strippedLine.startswith("--")
            ):
                continue
            currentLines.append(line)
            if strippedLine.endswith(";"):
                statements.append("\n".join(currentLines).strip())
                currentLines = []
        if currentLines:
            statements.append("\n".join(currentLines).strip())
        return statements

    def _isIgnoredDumpStatement(self, statement, allowedModelsByTableName):
        # DDL is never executed from the dump, peewee drops/creates the tables instead
        if "SET NAMES utf8mb4;" == statement:
            return True
        for tableName in allowedModelsByTableName:
            if statement == "DROP TABLE IF EXISTS `" + tableName + "`;":
                return True
            if statement.startswith("CREATE TABLE `" + tableName + "` ("):
                return True
        return False

    def _parseInsertDumpStatement(self, statement, allowedModelsByTableName):
        # expected single-line exporter format: INSERT INTO `table` (`databaseId`, ...)
        # VALUES (123, ...); returns (model, columnNames, values) or None if the statement
        # deviates in any way
        insertMatch = re.match(
            r"^INSERT INTO `([A-Za-z0-9_]+)` \(((?:`[A-Za-z0-9_]+`, )*`[A-Za-z0-9_]+`)\) "
            r"VALUES \((.*)\);$",
            statement,
            re.DOTALL,
        )
        if insertMatch is None:
            return None
        model = allowedModelsByTableName.get(insertMatch.group(1))
        if model is None:
            return None
        columnNames = [
            columnName.strip("`") for columnName in insertMatch.group(2).split(", ")
        ]
        if len(columnNames) != len(set(columnNames)):
            return None
        if columnNames[0] != "databaseId":
            return None
        for columnName in columnNames:
            if columnName not in model._meta.columns:
                return None
        values = self._parseInsertValuesText(insertMatch.group(3))
        if values is None or len(values) != len(columnNames):
            return None
        return (model, columnNames, values)

    def _parseInsertValuesText(self, valuesText):
        # tokenizes the VALUES(...) body into plain Python values, returns None on ANY
        # deviation. Only quoted string literals, NULL and numeric literals separated by
        # commas are accepted - unquoted parentheses/semicolons/backticks/comments
        # (subqueries, functions, statement smuggling, ON DUPLICATE KEY tails) can never
        # parse as a bare token and abort the import.
        values = []
        index = 0
        length = len(valuesText)
        expectValue = True
        while index < length:
            character = valuesText[index]
            if character == " ":
                index += 1
                continue
            if character == ",":
                if expectValue:
                    return None
                expectValue = True
                index += 1
                continue
            if not expectValue:
                return None
            if character == "'":
                parsedLiteral = self._parseQuotedDumpLiteral(valuesText, index)
                if parsedLiteral is None:
                    return None
                literalBody, index = parsedLiteral
                values.append(self._unescapeMySQLStringLiteral(literalBody))
            else:
                startIndex = index
                while (
                    index < length
                    and valuesText[index] != ","
                    and valuesText[index] != " "
                ):
                    index += 1
                bareValue = self._convertBareDumpToken(valuesText[startIndex:index])
                if bareValue is None:
                    return None
                values.append(bareValue[0])
            expectValue = False
        if expectValue:
            return None  # empty body or trailing comma
        return values

    def _parseQuotedDumpLiteral(self, text, startIndex):
        # startIndex points at the opening quote; returns (rawLiteralBody,
        # indexAfterClosingQuote) or None. Inside the literal a backslash always consumes
        # the next character (pymysql escaping) and a doubled '' is an escaped quote, so
        # an embedded "'); DROP TABLE ..." stays data.
        index = startIndex + 1
        length = len(text)
        literalBody = []
        while index < length:
            character = text[index]
            if character == "\\":
                if index + 1 >= length:
                    return None
                literalBody.append(character + text[index + 1])
                index += 2
                continue
            if character == "'":
                if index + 1 < length and text[index + 1] == "'":
                    literalBody.append("''")
                    index += 2
                    continue
                return ("".join(literalBody), index + 1)
            literalBody.append(character)
            index += 1
        return None  # unterminated literal

    def _convertBareDumpToken(self, token):
        # returns the value wrapped in a tuple or None on rejection
        # (NULL is a valid value, so a bare None cannot signal rejection)
        if "NULL" == token:
            return (None,)
        if re.match(r"^-?\d+$", token) is not None:
            return (int(token),)
        if re.match(r"^-?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$", token) is not None:
            return (float(token),)
        return None

    def _unescapeMySQLStringLiteral(self, literalBody):
        # reverses pymysql escape_string / doubled-quote escaping
        escapeMap = {
            "0": "\0",
            "n": "\n",
            "r": "\r",
            "t": "\t",
            "b": "\b",
            "Z": "\x1a",
            "'": "'",
            '"': '"',
            "\\": "\\",
        }
        resultCharacters = []
        index = 0
        length = len(literalBody)
        while index < length:
            character = literalBody[index]
            if character == "\\" and index + 1 < length:
                nextCharacter = literalBody[index + 1]
                resultCharacters.append(escapeMap.get(nextCharacter, nextCharacter))
                index += 2
                continue
            if character == "'" and index + 1 < length and literalBody[index + 1] == "'":
                resultCharacters.append("'")
                index += 2
                continue
            resultCharacters.append(character)
            index += 1
        return "".join(resultCharacters)

    ################################################################## DATABASE OPERATIONS
    def _handleReusableConnection(
        self,
        databaseCallMethode,
        withReusedConnection,
        methodeNameForLogging,
        defaultReturnValue=None,
    ):
        connected = None
        try:
            if withReusedConnection:
                if not self._isConnected:
                    self._logger.error("Database not connected. Check database-settings!")
                    return defaultReturnValue
            else:
                connected = self.connectoToDatabase()
            return databaseCallMethode()
        except Exception:
            errorMessage = "Database call error in method " + methodeNameForLogging
            self._logger.exception(errorMessage)

            if connected is False:
                # connectoToDatabase() told the user the reason already
                return defaultReturnValue

            # the startup check goes stale when the database is replaced at runtime, so
            # re-evaluate; the connection from this call is still open at this point
            try:
                self.recheckSchemeUpgradeNeeded(withReusedConnection=True)
            except Exception:
                pass

            if self._schemeUpgradeNeeded:
                # most likely cause: the model expects columns the old scheme doesn't have
                # yet
                self._passMessageToClient(
                    "error",
                    "DatabaseManager",
                    "The database scheme is outdated. "
                    "Open Plugin Settings -> Spool Manager Extended -> Storage to "
                    "upgrade it!",
                )
            else:
                self._passMessageToClient(
                    "error",
                    "DatabaseManager",
                    errorMessage + ". See OctoPrint.log for details!",
                )
            return defaultReturnValue
        finally:
            try:
                if not withReusedConnection:
                    # method is closeDatabase() - the underscore-prefixed name
                    # never existed, so this silently raised AttributeError and
                    # leaked the connection on every non-reused call
                    self.closeDatabase()
            except Exception:
                pass  # do nothing
        pass

    def _readMetaInformations(self, databaseSettings):
        # Scheme version and spool count of the database the settings point at, read over
        # a connection of its own - see _separateDatabase(). A database without the
        # plugin's tables has neither; copySpoolData() or saving the settings makes them.
        # Connecting to a local file that does not exist would make an empty one.
        if not databaseSettings.useExternal and not os.path.exists(
            databaseSettings.fileLocation
        ):
            return "-", "-"
        with self._separateDatabase(databaseSettings, limitWaiting=True) as database:
            if not self._tableExists(database, PluginMetaDataModel):
                self._requireRightToCreateTables(database)
                return "-", "-"
            schemeVersion = self._readSchemeVersion(database)
            spoolItemCount = SpoolModel.select().bind(database).count()
        return schemeVersion, spoolItemCount

    def loadDatabaseMetaInformations(self, databaseSettings=None):
        """Return metadata of the local and external database: schema and spool count."""
        # Works on copies and never assigns self._databaseSettings. It used to switch the
        # active settings to the local SQLite file for the local half - with no argument
        # (the Storage tab) by rewriting the live settings object in place - and connect
        # through the process-wide model binding, so every request running in the
        # meantime, writes included, went to the local SQLite file instead of the
        # configured database.
        if databaseSettings is None:
            databaseSettings = self._databaseSettings
        externalSettings = copy.copy(databaseSettings)
        localSettings = self.getLocalDatabaseSettings()

        # filelocation
        # backupname
        # scheme version
        # spoolitem count
        schemeVersionFromPlugin = CURRENT_DATABASE_SCHEME_VERSION
        localSchemeVersionFromDatabaseModel = "-"
        localSpoolItemCount = "-"
        externalSchemeVersionFromDatabaseModel = "-"
        externalSpoolItemCount = "-"
        # The errors are what the connection test shows, so they must stay informative
        # without naming host, port, user or the driver internals.
        localErrorMessage = ""
        # always read local meta data
        try:
            localSchemeVersionFromDatabaseModel, localSpoolItemCount = (
                self._readMetaInformations(localSettings)
            )
        except Exception as e:
            localErrorMessage = ErrorMessages.classifyConnectionError(e)
            self._logger.error("Connecting to local database not possible")
            self._logger.exception(e)

        externalErrorMessage = ""
        if externalSettings.useExternal:
            try:
                externalSchemeVersionFromDatabaseModel, externalSpoolItemCount = (
                    self._readMetaInformations(externalSettings)
                )
            except Exception as e:
                externalErrorMessage = ErrorMessages.classifyConnectionError(e)
                self._logger.exception(e)

        # "success" and "errorMessage" are about the database the settings point at. A
        # broken local file is no error of the external one.
        errorMessage = (
            externalErrorMessage if externalSettings.useExternal else localErrorMessage
        )

        # The database in use - not the one the argument describes, which for the Storage
        # tab's connection test is its unsaved selection. Only this one can be upgraded.
        activeDatabase = None
        if self._databaseSettings is not None:
            activeDatabase = (
                "external" if self._databaseSettings.useExternal else "internal"
            )

        return {
            "success": not errorMessage,
            "errorMessage": errorMessage,
            "localErrorMessage": localErrorMessage,
            "externalErrorMessage": externalErrorMessage,
            "activeDatabase": activeDatabase,
            "activeDatabaseType": self._databaseSettings.type
            if activeDatabase == "external"
            else None,
            "schemeVersionFromPlugin": schemeVersionFromPlugin,
            "localSchemeVersionFromDatabaseModel": localSchemeVersionFromDatabaseModel,
            "localSpoolItemCount": localSpoolItemCount,
            "externalSchemeVersionFromDatabaseModel": (
                externalSchemeVersionFromDatabaseModel
            ),
            "externalSpoolItemCount": externalSpoolItemCount,
        }

    def loadSpool(self, databaseId, withReusedConnection=False):
        """Return a spool by id, or None; ``lastKnownSpool`` tells why it is None."""

        def databaseCallMethode():
            try:
                result = SpoolModel.get_by_id(databaseId)
            except DoesNotExist:
                result = None
            self._rememberSpool(databaseId, result)
            return result

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "loadSpool"
        )

    def _rememberSpool(self, databaseId, spoolModel):
        # A copy: callers change the spool they work with, and what the browser gets has
        # texts in place of the numbers.
        self._lastKnownSpools[databaseId] = copy.deepcopy(spoolModel)

    def lastKnownSpool(self, databaseId):
        """Return a spool as ``loadSpool`` found it the last time it could read it.

        Returns:
            The spool, or None if the database did not have it. A spool that was never
            read has nothing but its id.
        """
        unknownSpool = SpoolModel(databaseId=databaseId, created=None, updated=None)
        return self._lastKnownSpools.get(databaseId, unknownSpool)

    def loadSpoolByCode(self, code, withReusedConnection=False):
        """Return the spool with the given code (such as an RFID tag UID), or None."""

        # Resolves a spool by its `code` field, used to map an RFID tag UID onto a spool
        # (see U1RfidManager). Templates are excluded: a template describes a product,
        # not the physical spool carrying the tag. Newest match wins if a UID was
        # assigned twice by accident.
        #
        # isTemplate is a nullable BooleanField; regular spools store NULL, not False
        # (see e.g. loadAllSpools()'s own template filter further below). `!= True`
        # evaluates to NULL - not TRUE - for a NULL column in SQL, which silently
        # excluded every regular spool and made every code lookup fail. Match the
        # (isTemplate == False) | (isTemplate == None) pattern used elsewhere instead.
        def databaseCallMethode():
            if code is None or len(str(code).strip()) == 0:
                return None
            return (
                SpoolModel.select()
                .where(
                    (SpoolModel.code == str(code).strip())
                    & ((SpoolModel.isTemplate == False) | (SpoolModel.isTemplate == None))
                )
                .order_by(SpoolModel.databaseId.desc())
                .first()
            )

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "loadSpoolByCode"
        )

    def loadSpoolByRfidTagKey(self, rfidTagKey, withReusedConnection=False):
        """Return the newest spool with the given RFID tag key, or None."""

        # Resolves a spool by its `rfidTagKey` field - the stable per-spool key derived
        # from a tag's UID: its last 4 hex chars for a 4-byte UID, the whole UID for a
        # 7/8-byte one (see U1RfidManager.deriveRfidTagKey()). Separate from
        # loadSpoolByCode()/`code`, which is a free-text field a spool may already use
        # for its own serial number.
        # Same template-exclusion and newest-match-wins semantics as loadSpoolByCode().
        def databaseCallMethode():
            if rfidTagKey is None or len(str(rfidTagKey).strip()) == 0:
                return None
            return (
                SpoolModel.select()
                .where(
                    (SpoolModel.rfidTagKey == str(rfidTagKey).strip())
                    & ((SpoolModel.isTemplate == False) | (SpoolModel.isTemplate == None))
                )
                .order_by(SpoolModel.databaseId.desc())
                .first()
            )

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "loadSpoolByRfidTagKey"
        )

    def loadOwnWriteSpoolByRfidTagKey(self, rfidTagKey, withReusedConnection=False):
        """Return the spool whose tag key the plugin taught in after writing the tag.

        Only spools with the source ``ownWrite`` count; returns None if there is none.
        """

        # The spool whose rfidTagKey the plugin taught in after writing that very tag
        # itself (rfidTagKeySource "ownWrite", see common/RfidKeyCollision.py), or None.
        # Unlike loadSpoolByRfidTagKey() it only considers such spools: when a typed-in
        # key shares the value, the newest-match-wins pick there could land on the wrong
        # one and hide the spool the tag was actually written for.
        def databaseCallMethode():
            if rfidTagKey is None or len(str(rfidTagKey).strip()) == 0:
                return None
            return (
                SpoolModel.select()
                .where(
                    (SpoolModel.rfidTagKey == str(rfidTagKey).strip())
                    & (
                        SpoolModel.rfidTagKeySource
                        == RfidKeyCollision.RFID_TAG_KEY_SOURCE_OWN_WRITE
                    )
                    & ((SpoolModel.isTemplate == False) | (SpoolModel.isTemplate == None))
                )
                .order_by(SpoolModel.databaseId.desc())
                .first()
            )

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "loadOwnWriteSpoolByRfidTagKey"
        )

    def markRfidTagKeySource(
        self, databaseId, rfidTagKey, rfidTagKeySource, withReusedConnection=False
    ):
        """Record where a spool's RFID tag key came from, without a spool version bump."""

        # Records where a spool's rfidTagKey came from (SpoolModel.rfidTagKeySource)
        # without going through saveSpool(): the source is bookkeeping, not spool content,
        # so it neither bumps the version nor counts as a concurrent edit. An edit dialog
        # open on the same spool still saves without a conflict, and that save keeps the
        # source as long as it leaves the key alone
        # (SpoolManagerAPI._updateSpoolModelFromJSONData).
        #
        # Matches on the key as well: a key changed in the meantime is no longer the one
        # the source describes. Returns the number of rows changed (0 or 1), None on a
        # database error.
        def databaseCallMethode():
            return (
                SpoolModel.update(rfidTagKeySource=rfidTagKeySource)
                .where(
                    (SpoolModel.databaseId == databaseId)
                    & (SpoolModel.rfidTagKey == rfidTagKey)
                )
                .execute()
            )

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "markRfidTagKeySource"
        )

    def releaseRfidTagKey(
        self, rfidTagKey, keepDatabaseId, ownWriteOnly=True, withReusedConnection=False
    ):
        """Take an RFID tag key away from every spool but one.

        Args:
            rfidTagKey: The key of the tag that now belongs to ``keepDatabaseId``.
            keepDatabaseId: The spool that is left alone, whatever key it has.
            ownWriteOnly: Only take keys the plugin taught in after writing the tag; a
                key typed in or taught from a read stays.

        Returns:
            The spools that had the key, as ``{"databaseId", "displayName"}``.
        """

        # A tag written for one spool and then for another is the second spool's. Its key
        # left on the first one would still find that spool: on the U1 the tag would
        # select a spool it is no longer on, and the print would be booked there.
        #
        # Unlike markRfidTagKeySource() this changes what the spool is found by, so it
        # bumps the version like saveSpool() does: an edit dialog open on that spool gets
        # the conflict question instead of writing the key back unnoticed.
        #
        # Templates are left out, as in loadSpoolByRfidTagKey(): no scan finds them.
        def databaseCallMethode():
            if rfidTagKey is None or len(str(rfidTagKey).strip()) == 0:
                return []
            holdsKey = (
                (SpoolModel.rfidTagKey == str(rfidTagKey).strip())
                & (SpoolModel.databaseId != keepDatabaseId)
                & ((SpoolModel.isTemplate == False) | (SpoolModel.isTemplate == None))
            )
            if ownWriteOnly:
                holdsKey &= (
                    SpoolModel.rfidTagKeySource
                    == RfidKeyCollision.RFID_TAG_KEY_SOURCE_OWN_WRITE
                )
            with self._database.atomic():
                released = [
                    {"databaseId": spool.databaseId, "displayName": spool.displayName}
                    for spool in SpoolModel.select()
                    .where(holdsKey)
                    .order_by(SpoolModel.databaseId)
                ]
                if released:
                    SpoolModel.update(
                        rfidTagKey=None,
                        rfidTagKeySource=None,
                        version=fn.COALESCE(SpoolModel.version, 1) + 1,
                        updated=datetime.datetime.now(),
                    ).where(holdsKey).execute()
            return released

        return self._handleReusableConnection(
            databaseCallMethode,
            withReusedConnection,
            "releaseRfidTagKey",
            defaultReturnValue=[],
        )

    def countSpoolsByRfidTagKey(self, rfidTagKey, withReusedConnection=False):
        """Return the number of spools with the given RFID tag key."""

        # How many spools loadSpoolByRfidTagKey() had to choose between. That method
        # returns the newest match and says nothing about the others, so a caller cannot
        # tell an unambiguous hit from an arbitrary pick - see common/RfidKeyCollision.py
        # for why that distinction matters (4-byte UIDs are keyed on 4 hex characters,
        # real collision measured).
        #
        # Deliberately a separate method rather than a change to loadSpoolByRfidTagKey():
        # every existing caller of that one keeps behaving exactly as before.
        def databaseCallMethode():
            if rfidTagKey is None or len(str(rfidTagKey).strip()) == 0:
                return 0
            return (
                SpoolModel.select()
                .where(
                    (SpoolModel.rfidTagKey == str(rfidTagKey).strip())
                    & ((SpoolModel.isTemplate == False) | (SpoolModel.isTemplate == None))
                )
                .count()
            )

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "countSpoolsByRfidTagKey"
        )

    def loadSpoolTemplates(self, withReusedConnection=False):
        """Return the spools marked as templates."""

        def databaseCallMethode():
            # PostgreSQL moves a changed row to the end without an order
            return (
                SpoolModel.select()
                .where(SpoolModel.isTemplate == True)
                .order_by(SpoolModel.databaseId)
            )

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "loadSpoolTemplates"
        )

    def getMaxSpoolDatabaseId(self, withReusedConnection=False):
        """Return the highest spool id, or None if there are no spools."""

        def databaseCallMethode():
            return SpoolModel.select(fn.MAX(SpoolModel.databaseId)).scalar()

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "getMaxSpoolDatabaseId"
        )

    def loadAllSpoolsByQuery(
        self, tableQuery=None, withReusedConnection=False, databaseSettings=None
    ):
        """Return the spools matching the table query (filter, sort and page)."""
        # With databaseSettings: the spools of that database, read over a connection of
        # its own (see _separateDatabase) and returned as a list, since the connection is
        # gone afterwards. Unlike the default path, errors are raised to the caller.

        def databaseCallMethode():
            if tableQuery is None:
                return SpoolModel.select().order_by(SpoolModel.created.desc())

            sortColumn = tableQuery["sortColumn"]
            sortOrder = tableQuery["sortOrder"]
            filterName = tableQuery["filterName"]

            if (
                "selectedPageSize" in tableQuery
                and StringUtils.to_native_str(tableQuery["selectedPageSize"]) == "all"
            ):
                myQuery = SpoolModel.select()
            else:
                offset = int(tableQuery["from"])
                limit = int(tableQuery["to"])
                myQuery = SpoolModel.select().offset(offset).limit(limit)

            myQuery = self._applyTableQueryFilters(myQuery, tableQuery)

            # mySqlText = myQuery.sql()

            if "onlyTemplates" in filterName:
                myQuery = myQuery.where(SpoolModel.isTemplate == True)
            else:
                if "noTemplates" in filterName:
                    myQuery = myQuery.where(
                        (SpoolModel.isTemplate == False) | (SpoolModel.isTemplate == None)
                    )
                if "hideEmptySpools" in filterName:
                    myQuery = myQuery.where(
                        (SpoolModel.remainingWeight > 0)
                        | (SpoolModel.remainingWeight == None)
                    )
                if "hideInactiveSpools" in filterName:
                    myQuery = myQuery.where(SpoolModel.isActive == True)

            return myQuery.order_by(*self._tableOrder(sortColumn, sortOrder))

        if databaseSettings is not None:
            with self._separateDatabase(databaseSettings) as database:
                return list(databaseCallMethode().bind(database))

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "loadAllSpoolsByQuery"
        )

    @staticmethod
    def _tableOrder(sortColumn, sortOrder):
        # The id last makes the order of the spools unambiguous. PostgreSQL may put equal
        # ones in another order for every page: some spools were on two pages, others on
        # none.
        order = [SpoolModel.databaseId.asc()]
        sortField = {
            "displayName": fn.Lower(SpoolModel.displayName),
            "databaseId": SpoolModel.databaseId,
            "lastUse": SpoolModel.lastUse,
            "firstUse": SpoolModel.firstUse,
            "remaining": SpoolModel.remainingWeight,
            "material": SpoolModel.material,
        }.get(sortColumn)
        if sortField is not None:
            # No value counts as the smallest one, as in SQLite and MySQL. PostgreSQL has
            # it the other way round: the spools never used were the last used ones.
            if "desc" == sortOrder:
                order.insert(0, sortField.desc(nulls="LAST"))
            else:
                order.insert(0, sortField.asc(nulls="FIRST"))
        return order

    def _applyTableQueryFilters(self, myQuery, tableQuery):
        if tableQuery is None:
            return myQuery

        filterName = StringUtils.to_native_str(tableQuery.get("filterName", ""))

        if "materialFilter" in tableQuery:
            materialFilter = tableQuery["materialFilter"]
            vendorFilter = tableQuery["vendorFilter"]
            colorFilter = tableQuery["colorFilter"]

            # materialFilter
            # u'ABS,PLA'
            # u''
            # u'all'
            materialFilter = StringUtils.to_native_str(materialFilter)
            if materialFilter != "all":
                if StringUtils.isEmpty(materialFilter):
                    myQuery = myQuery.where(SpoolModel.material == "")
                else:
                    allMaterials = materialFilter.split(",")
                    myQuery = myQuery.where(SpoolModel.material.in_(allMaterials))

            # vendorFilter
            # u'MatterMost,TheFactory'
            # u''
            # u'all'
            vendorFilter = StringUtils.to_native_str(vendorFilter)
            if vendorFilter != "all":
                if StringUtils.isEmpty(vendorFilter):
                    myQuery = myQuery.where(SpoolModel.vendor == "")
                else:
                    allVendors = vendorFilter.split(",")
                    myQuery = myQuery.where(SpoolModel.vendor.in_(allVendors))

            # colorFilter
            # u'#ff0000;red,#ff0000;keinRot,#ff0000;deinRot,'
            # u'#ff0000;meinRot,#ffff00;yellow'
            # u''
            # u'all'
            colorFilter = StringUtils.to_native_str(colorFilter)
            if colorFilter != "all" and StringUtils.isNotEmpty(colorFilter):
                allColorObjects = colorFilter.split(",")
                allColors = []
                allColorNames = []
                for colorObject in allColorObjects:
                    colorCodeColorName = colorObject.split(";")
                    color = colorCodeColorName[0]
                    colorName = colorCodeColorName[1]
                    allColors.append(color)
                    allColorNames.append(colorName)
                myQuery = myQuery.where(SpoolModel.color.in_(allColors))
                myQuery = myQuery.where(SpoolModel.colorName.in_(allColorNames))

        # Text search (issue #22 / #44 preparation): case-insensitive match across
        # the same user-facing fields as sidebar select plus optional note text.
        textFilter = (
            StringUtils.to_native_str(tableQuery.get("textFilter", "")).strip().lower()
        )
        if StringUtils.isNotEmpty(textFilter):
            myQuery = myQuery.where(
                (fn.Lower(SpoolModel.material).contains(textFilter))
                | (fn.Lower(SpoolModel.vendor).contains(textFilter))
                | (fn.Lower(SpoolModel.displayName).contains(textFilter))
                | (fn.Lower(SpoolModel.colorName).contains(textFilter))
                | (fn.Lower(SpoolModel.noteText).contains(textFilter))
            )

        if "onlyTemplates" in filterName:
            myQuery = myQuery.where(SpoolModel.isTemplate == True)
        else:
            if "noTemplates" in filterName:
                myQuery = myQuery.where(
                    (SpoolModel.isTemplate == False) | (SpoolModel.isTemplate == None)
                )
            if "hideEmptySpools" in filterName:
                myQuery = myQuery.where(
                    (SpoolModel.remainingWeight > 0)
                    | (SpoolModel.remainingWeight == None)
                )
            if "hideInactiveSpools" in filterName:
                myQuery = myQuery.where(SpoolModel.isActive == True)

        return myQuery

    # suppressConflictMessage: the HTTP API reports concurrent-modification conflicts
    # itself (409 + a dialog that offers reload/overwrite). Without this flag the caller
    # would get the 409 *and* this socket popup, so the user has to dismiss a second,
    # redundant error. Callers without an HTTP response - print usage booking, CSV import
    # - leave it False, because there the popup is the only feedback the user ever gets.
    def saveSpool(
        self, spoolModel, withReusedConnection=False, suppressConflictMessage=False
    ):
        """Insert or update a spool, detecting concurrent edits by its version.

        The outcome is available afterwards from ``getLastSaveOutcome``.
        """

        def databaseCallMethode():
            # databaseId = model.get_id()
            # if (databaseId != None):
            # 	# we need to update and we need to make
            # 	spoolModel = self.loadSpool(databaseId)
            # 	if (spoolModel == None):
            # 		self._passMessageToClient("error", "DatabaseManager",
            # 								  "Could not update the Spool, because it is
            # 								      already deleted!")
            # 		return
            # 	else:
            # 		versionFromUI = model.version if model.version != None else 1
            # 		versionFromDatabase = spoolModel.version if spoolModel.version != None
            # 		    else 1
            # 		if (versionFromUI != versionFromDatabase):
            # 			self._passMessageToClient("error", "DatabaseManager",
            # 									  "Could not update the Spool, because
            # 									      someone already modified the spool.
            # 									      Do a reload!")
            # 			return

            with self._database.atomic() as transaction:  # Opens new transaction.
                try:
                    databaseId = spoolModel.databaseId
                    if databaseId is not None:
                        versionFromUI = None
                        # we need to update and we need to make sure nobody else modify
                        # the data
                        currentSpoolModel = self._loadSpoolForUpdate(databaseId)
                        if currentSpoolModel is None:
                            self._threadState.lastSaveOutcome = SAVE_OUTCOME_DELETED
                            if not suppressConflictMessage:
                                self._passMessageToClient(
                                    "error",
                                    "DatabaseManager",
                                    "Could not update the Spool, because it is already "
                                    "deleted!",
                                )
                            return
                        else:
                            versionFromUI = (
                                spoolModel.version
                                if spoolModel.version is not None
                                else 1
                            )
                            versionFromDatabase = (
                                currentSpoolModel.version
                                if currentSpoolModel.version is not None
                                else 1
                            )
                            if versionFromUI != versionFromDatabase:
                                self._threadState.lastSaveOutcome = (
                                    SAVE_OUTCOME_VERSION_CONFLICT
                                )
                                if not suppressConflictMessage:
                                    self._passMessageToClient(
                                        "error",
                                        "DatabaseManager",
                                        "Could not update the Spool, because someone "
                                        "already modified the spool. Do a manuel reload!",
                                    )
                                return
                        # okay fits, increase version
                        newVersion = versionFromUI + 1
                        spoolModel.version = newVersion

                    # Not needed any more, we have multi-temlates
                    # if (spoolModel.isTemplate == True):
                    # 	#  remove template flag from last templateSpool
                    # 	SpoolModel.update({SpoolModel.isTemplate:
                    # 	    False}).where(SpoolModel.isTemplate == True).execute()

                    # "updated" only ever had its column default, so it kept the creation
                    # time through every later save. Set here, after the version check, so
                    # a refused save never reaches it - and on the one path every spool
                    # change takes.
                    spoolModel.updated = datetime.datetime.now()
                    spoolModel.save()
                    databaseId = spoolModel.get_id()
                except Exception:
                    # Because this block of code is wrapped with "atomic", a
                    # new transaction will begin automatically after the call
                    # to rollback().
                    transaction.rollback()
                    self._logger.exception("Could not insert Spool into database")

                    self._passMessageToClient(
                        "error",
                        "DatabaseManager",
                        "Could not insert the spool into the database. See OctoPrint.log "
                        "for details!",
                    )
                    # Nothing was written. Answering with the id - still set from the
                    # update check above - reported the failed save as stored, and the
                    # caller adopted the version bumped above for its next save.
                    return None

            # Committed by the end of the block and nowhere else: a commit inside it
            # begins another transaction, and when that failed, a stored spool counted as
            # not saved and the filament of a print was booked again.
            self._threadState.lastSaveOutcome = SAVE_OUTCOME_SAVED
            # not a new one: its creation time is not yet as the database has it
            if self._lastKnownSpools.get(databaseId) is not None:
                self._rememberSpool(databaseId, spoolModel)
            return databaseId

        # always recalculate the remaining weight (total - used)
        totalWeight = spoolModel.totalWeight
        usedWeight = spoolModel.usedWeight
        if totalWeight is not None:
            if usedWeight is None:
                usedWeight = 0.0
            remainingWeight = Transformer.calculateRemainingWeight(
                usedWeight, totalWeight
            )
            spoolModel.remainingWeight = remainingWeight

        # stays at "database error" unless databaseCallMethode() gets far enough to say
        # otherwise - e.g. when _handleReusableConnection() finds no connection at all
        self._threadState.lastSaveOutcome = SAVE_OUTCOME_DATABASE_ERROR
        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "saveSpool"
        )

    def _loadSpoolForUpdate(self, databaseId):
        # The stored spool or None, locked until the end of the transaction. Without the
        # lock two OctoPrints saving the same spool both read the version before the
        # other's save: one of the changes was lost in PostgreSQL, and MariaDB answered
        # with a database error. SQLite has no such lock and lets one writer in at a time.
        query = SpoolModel.select().where(SpoolModel.databaseId == databaseId)
        if self._database.for_update:
            query = query.for_update()
        return query.first()

    def getLastSaveOutcome(self):
        """Return the outcome of this thread's last ``saveSpool`` call."""
        # Why the calling thread's last saveSpool() returned what it did - one of the
        # SAVE_OUTCOME_* values, or None before the first save. Per thread, like the
        # connection state, so a parallel save cannot overwrite the answer.
        return getattr(self._threadState, "lastSaveOutcome", None)

    def countSpoolsByQuery(self, tableQuery=None, withReusedConnection=False):
        """Return the number of spools matching the table query filters."""

        def databaseCallMethode():
            myQuery = SpoolModel.select()
            myQuery = self._applyTableQueryFilters(myQuery, tableQuery)
            return myQuery.count()

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "countSpoolsByQuery"
        )

    def countAllSpools(self, withReusedConnection=False):
        """Return the number of spools."""

        # Grand total of every row in the table - spools, inactive spools and templates -
        # with no filters applied. Used for the "(N Spools in Database)" display.
        def databaseCallMethode():
            return SpoolModel.select().count()

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "countAllSpools"
        )

    def loadCatalogVendors(self, withReusedConnection=False):
        """Return the vendors used by the spools."""

        def databaseCallMethode():
            result = set()
            result.add("")
            myQuery = SpoolModel.select(SpoolModel.vendor).distinct()
            for spool in myQuery:
                value = spool.vendor
                if value is not None:
                    result.add(value)
            return result

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "loadCatalogVendors", set()
        )

    def loadCatalogMaterials(self, withReusedConnection=False):
        """Return the materials used by the spools."""

        def databaseCallMethode():
            result = set()
            myQuery = SpoolModel.select(SpoolModel.material).distinct()
            for spool in myQuery:
                value = spool.material
                if value is not None:
                    result.add(value)
            return result

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "loadCatalogMaterials", set()
        )

    def loadCatalogLabels(self, tableQuery, withReusedConnection=False):
        """Return the labels used by the spools."""

        def databaseCallMethode():
            result = set()
            myQuery = SpoolModel.select(SpoolModel.labels).distinct()
            for spool in myQuery:
                value = spool.labels
                if value is not None:
                    # a row holding the string "null" (or any non-list payload) used to
                    # raise here and take the whole label catalog down, which disables the
                    # spool search in the UI. Skip such rows instead of failing the entire
                    # query.
                    try:
                        spoolLabels = json.loads(value)
                    except ValueError:
                        self._logger.warning(
                            "Ignoring unparsable labels value '" + str(value) + "'"
                        )
                        continue
                    if not isinstance(spoolLabels, list):
                        continue
                    for singleLabel in spoolLabels:
                        result.add(singleLabel)
            return result

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "loadCatalogLabels", set()
        )

    def loadCatalogColors(self, withReusedConnection=False):
        """Return the colors and color names used by the spools."""

        def databaseCallMethode():
            result = []
            myQuery = SpoolModel.select(SpoolModel.color, SpoolModel.colorName).distinct()
            for spool in myQuery:
                if spool.color is not None and spool.colorName:
                    colorInfo = {
                        "colorId": spool.color + ";" + spool.colorName,
                        "color": spool.color,
                        "colorName": spool.colorName,
                    }
                    result.append(colorInfo)
            return result

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "loadCatalogColors", set()
        )

    def deleteSpool(self, databaseId, withReusedConnection=False):
        """Delete a spool.

        Returns:
            True if the spool was deleted, False if it was gone already, None on failure;
            the browser was told why then.
        """

        def databaseCallMethode():
            with self._database.atomic() as transaction:  # Opens new transaction.
                try:
                    # first delete relations
                    # n = FilamentModel.delete().where(FilamentModel.printJob ==
                    #     databaseId).execute()
                    # n = TemperatureModel.delete().where(TemperatureModel.printJob ==
                    #     databaseId).execute()

                    return SpoolModel.delete_by_id(databaseId) > 0
                except Exception as e:
                    # Because this block of code is wrapped with "atomic", a
                    # new transaction will begin automatically after the call
                    # to rollback().
                    transaction.rollback()
                    self._logger.exception(
                        "Could not delete spool from database:" + str(e)
                    )

                    self._passMessageToClient(
                        "error",
                        "Spool-DatabaseManager",
                        "Could not delete the spool ('"
                        + str(databaseId)
                        + "') from the database. See OctoPrint.log for details!",
                    )
                    return None
                pass

        return self._handleReusableConnection(
            databaseCallMethode, withReusedConnection, "deleteSpool"
        )
