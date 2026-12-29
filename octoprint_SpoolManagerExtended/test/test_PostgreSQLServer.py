"""Tests against a real PostgreSQL server, skipped without one.

SPOOLMANAGER_TEST_POSTGRES names the server and a user who may create databases and
roles, like postgresql://postgres:password@localhost:5432/postgres. Every test works in a
database of its own and removes it again.
"""

import copy
import logging
import os
import pathlib
import re
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import closing
from urllib.parse import urlsplit

import psycopg2
from playhouse.shortcuts import model_to_dict

from octoprint_SpoolManagerExtended.DatabaseManager import (
    CURRENT_DATABASE_SCHEME_VERSION,
    MODELS,
    SAVE_OUTCOME_VERSION_CONFLICT,
    DatabaseManager,
)
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel

SERVER = os.environ.get("SPOOLMANAGER_TEST_POSTGRES")
DOCUMENTATION = pathlib.Path(__file__).parents[2] / "docs" / "Configuration.md"

# The tables of SpoolManager 1.3.0, the first version with PostgreSQL, and a spool. There
# was never an older scheme version than its 4 in PostgreSQL.
OLDEST_SCHEME = """
CREATE TABLE spo_pluginmetadatamodel (
  "databaseId" SERIAL NOT NULL PRIMARY KEY,
  "created" TIMESTAMP NOT NULL, "updated" TIMESTAMP NOT NULL,
  "version" SMALLINT, "originator" CHAR(60),
  "key" VARCHAR(255) NOT NULL, "value" VARCHAR(255) NOT NULL
);
CREATE TABLE spo_spoolmodel (
  "databaseId" SERIAL NOT NULL PRIMARY KEY,
  "created" TIMESTAMP NOT NULL, "updated" TIMESTAMP NOT NULL,
  "version" SMALLINT, "originator" CHAR(60), "isActive" BOOLEAN, "isTemplate" BOOLEAN,
  "displayName" VARCHAR(255), "vendor" VARCHAR(255), "totalWeight" REAL,
  "spoolWeight" REAL, "usedWeight" REAL, "remainingWeight" REAL, "totalLength" INTEGER,
  "usedLength" INTEGER, "code" VARCHAR(255), "firstUse" TIMESTAMP, "lastUse" TIMESTAMP,
  "purchasedFrom" VARCHAR(255), "purchasedOn" DATE, "cost" REAL, "costUnit" VARCHAR(255),
  "labels" TEXT, "noteText" TEXT, "noteDeltaFormat" TEXT, "noteHtml" TEXT,
  "material" VARCHAR(255), "materialCharacteristic" VARCHAR(255), "density" REAL,
  "diameter" REAL, "diameterTolerance" REAL, "colorName" VARCHAR(255),
  "color" VARCHAR(255), "flowRateCompensation" INTEGER, "temperature" INTEGER,
  "bedTemperature" INTEGER, "enclosureTemperature" INTEGER
);
INSERT INTO spo_pluginmetadatamodel ("created", "updated", "key", "value")
  VALUES (now(), now(), 'databaseSchemeVersion', '4');
INSERT INTO spo_spoolmodel
  ("created", "updated", "displayName", "colorName", "totalWeight", "usedWeight")
  VALUES (now(), now(), 'Old spool', 'galaxy purple', 1000, 100);
"""


@unittest.skipUnless(SERVER, "SPOOLMANAGER_TEST_POSTGRES does not name a server")
class TestPostgreSQLServer(unittest.TestCase):
    def setUp(self):
        for model in MODELS:
            self.addCleanup(model.bind, model._meta.database)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.name = "spoolmanager_test_" + uuid.uuid4().hex
        self._sql("CREATE DATABASE " + self.name, database=None)
        self.addCleanup(self._dropDatabase)

        server = urlsplit(SERVER)
        self.settings = DatabaseManager.DatabaseSettings()
        self.settings.useExternal = True
        self.settings.type = "postgres"
        self.settings.host = server.hostname
        self.settings.port = server.port or 5432
        self.settings.name = self.name
        self.settings.user = server.username
        self.settings.password = server.password
        self.settings.baseFolder = folder.name
        self.messages = []
        self.manager = self._start()

    def _dropDatabase(self):
        self.manager.closeDatabase()
        self._sql(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE datname = '%s'" % self.name,
            database=None,
        )
        self._sql("DROP DATABASE " + self.name, database=None)

    def _sql(self, statement, database=""):
        # in the database of the test, or in the one of SERVER for None
        address = SERVER if database is None else self._addressOfTheTest()
        with closing(psycopg2.connect(address)) as connection:
            connection.autocommit = True
            with connection.cursor() as cursor:
                cursor.execute(statement)
                return cursor.fetchall() if cursor.description else None

    def _addressOfTheTest(self):
        return urlsplit(SERVER)._replace(path="/" + self.name).geturl()

    def _start(self, **changedSettings):
        # what the start of OctoPrint does with the database
        settings = copy.copy(self.settings)
        for name, value in changedSettings.items():
            setattr(settings, name, value)
        for model in MODELS:
            model.bind(None)
        manager = DatabaseManager(logging.getLogger("test.postgresServer"), False)
        manager.initDatabase(settings, lambda *message: self.messages.append(message))
        return manager

    def _save(self, **values):
        databaseId = self.manager.saveSpool(SpoolModel(**values))
        self.assertIsNotNone(databaseId, self.messages)
        return databaseId

    def _reasonOf(self, **changedSettings):
        settings = copy.copy(self.settings)
        for name, value in changedSettings.items():
            setattr(settings, name, value)
        return self.manager.loadDatabaseMetaInformations(settings)["errorMessage"]

    def test_theSpoolsAreStillThereAfterARestart(self):
        databaseId = self._save(
            displayName="Öl-Grün 日本",
            material="PLA",
            density=1.24,
            totalWeight=1000.0,
            usedWeight=12.5,
            usedLength=4200.7,
            isActive=True,
            noteText="two\nlines",
        )
        saved = model_to_dict(self.manager.loadSpool(databaseId))

        self.manager = self._start()

        self.assertEqual(model_to_dict(self.manager.loadSpool(databaseId)), saved)
        self.assertEqual(saved["displayName"], "Öl-Grün 日本")
        self.assertEqual((saved["remainingWeight"], saved["usedLength"]), (987.5, 4201))
        self.assertEqual(self.messages, [])

    def test_theSpoolsSurviveAMissingSchemeVersion(self):
        databaseId = self._save(displayName="Red")
        self._sql("DELETE FROM spo_pluginmetadatamodel")

        self.manager = self._start()

        self.assertEqual(self.manager.loadSpool(databaseId).displayName, "Red")
        self.assertEqual(
            self.manager.readSchemeVersion(self.settings), CURRENT_DATABASE_SCHEME_VERSION
        )

    def test_theTablesAreFoundInEverySchemaOfTheSearchPath(self):
        self._sql("DROP TABLE spo_spoolmodel, spo_pluginmetadatamodel")
        self._sql("CREATE SCHEMA spools")
        self._sql("ALTER DATABASE %s SET search_path TO spools" % self.name)
        self.manager = self._start()
        databaseId = self._save(displayName="Red")
        self._sql("CREATE SCHEMA before")
        self._sql("ALTER DATABASE %s SET search_path TO before, spools" % self.name)

        self.manager = self._start()

        self.assertEqual(self.manager.loadSpool(databaseId).displayName, "Red")
        metaData = self.manager.loadDatabaseMetaInformations(self.settings)
        self.assertEqual(metaData["externalSpoolItemCount"], 1)
        # copying takes a database without tables for an empty one
        self.assertFalse(self.manager.copySpoolData(self.settings)["success"])
        self.assertEqual(self._sql("SELECT count(*) FROM spools.spo_spoolmodel"), [(1,)])

    def test_copiedSpoolsKeepTheirIdsAndNewOnesGetAFreeOne(self):
        local = self.manager.getLocalDatabaseSettings()
        self.manager.createMissingTables(local)
        with self.manager._separateDatabase(local) as database:
            for databaseId in (3, 7):
                self.manager._insertSpool(
                    database, {"databaseId": databaseId, "noteText": "PostgreSQL has\0no"}
                )

        copied = self.manager.copySpoolData(self.settings)

        self.assertEqual(copied, {"success": True, "copySpoolCount": 2})
        self.assertEqual(self.manager.loadSpool(3).noteText, "PostgreSQL hasno")
        self.assertEqual(self._save(displayName="new"), 8)

    def test_everySpoolIsOnExactlyOnePageOfTheTable(self):
        databaseIds = [self._save(material="PLA") for _ in range(25)]
        # an update moves the row, and with it the order of equal spools
        self._sql('UPDATE spo_spoolmodel SET version = 5 WHERE "databaseId" % 3 = 0')
        for sortColumn in ("displayName", "lastUse", "material", "remaining"):
            with self.subTest(sortColumn):
                shown = []
                for offset in range(0, 25, 5):
                    page = self.manager.loadAllSpoolsByQuery(
                        {
                            "from": str(offset),
                            "to": "5",
                            "sortColumn": sortColumn,
                            "sortOrder": "desc",
                            "filterName": "",
                        }
                    )
                    shown += [spool.databaseId for spool in page]
                self.assertEqual(sorted(shown), databaseIds)

    def test_aSpoolIsNotSavedOverTheChangeOfAnotherOctoPrint(self):
        spool = self.manager.loadSpool(self._save(displayName="Red", version=1))
        spool.displayName = "Blue"
        outcomes = []

        def save():
            self.manager.saveSpool(spool, suppressConflictMessage=True)
            outcomes.append(self.manager.getLastSaveOutcome())

        saving = threading.Thread(target=save)
        with self.manager._separateDatabase(self.settings) as other, other.atomic():
            SpoolModel.update(noteText="dry it", version=2).bind(other).execute()
            saving.start()
            time.sleep(1)
            self.assertEqual(outcomes, [], "did not wait for the other one")
        saving.join(10)

        self.assertEqual(outcomes, [SAVE_OUTCOME_VERSION_CONFLICT])
        spool = self.manager.loadSpool(spool.databaseId)
        self.assertEqual((spool.displayName, spool.noteText), ("Red", "dry it"))

    def test_theReasonOfAFailedConnection(self):
        self.assertEqual(
            self._reasonOf(password="wrong"),
            "Access denied. Check the user name and password.",
        )
        self.assertEqual(
            self._reasonOf(name="no_such_database"),
            "The database does not exist on the server. Check the database name.",
        )
        self.assertEqual(self._reasonOf(), "")

    def test_aUserWithoutTheRightToCreateTables(self):
        user = {"user": self.name, "password": "secret"}
        self._sql("DROP TABLE spo_spoolmodel, spo_pluginmetadatamodel")
        self._sql("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        self._sql("CREATE ROLE %s LOGIN PASSWORD 'secret'" % self.name)
        self.addCleanup(self._sql, "DROP ROLE " + self.name, database=None)
        self.addCleanup(self._sql, "DROP OWNED BY " + self.name)

        self.manager = self._start(**user)  # OctoPrint would disable a plugin that fails

        self.assertIn("grant CREATE on the schema", self._reasonOf(**user))

    def test_theDocumentedUpgrade(self):
        documentation = DOCUMENTATION.read_text(encoding="utf-8")
        sql = re.search(r"```sql\n(BEGIN;.*?COMMIT;)\n```", documentation, re.S).group(1)
        self.assertIn("SET value = '%d'" % CURRENT_DATABASE_SCHEME_VERSION, sql)
        columns = self._columns()
        self._sql("DROP TABLE spo_spoolmodel, spo_pluginmetadatamodel")
        self._sql(OLDEST_SCHEME)
        self.assertTrue(self._start().isSchemeUpgradeNeeded())

        self._sql(sql)

        self.manager = self._start()
        self.assertFalse(self.manager.isSchemeUpgradeNeeded())
        self.assertEqual(self._columns(), columns)
        spool = self.manager.loadSpool(1)
        self.assertEqual(spool.displayName, "Old spool")
        self.assertEqual(spool.colorName, "Galaxy Purple")
        self.assertEqual(spool.remainingWeight, 900.0)

    def _columns(self):
        return self._sql(
            "SELECT column_name, data_type, character_maximum_length, is_nullable"
            " FROM information_schema.columns WHERE table_name = 'spo_spoolmodel'"
            " ORDER BY column_name"
        )


if __name__ == "__main__":
    unittest.main()
