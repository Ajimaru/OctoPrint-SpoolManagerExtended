"""Tests for the scheme migrations that change the spools, on tables of that version.

They read whole spools through the current model. A table of an older version lacks the
columns added since, so the query failed, and the migration was skipped with nothing but
a line in the log: no color name was normalized and no remaining weight was calculated.
"""

import logging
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

# the columns each version added
ADDED_COLUMNS = {
    8: ("batchNumber",),
    9: ("finish",),
    10: ("rfidTagKey",),
    11: ("minTemperature", "maxTemperature", "minBedTemperature", "maxBedTemperature"),
    12: ("dryingTemperature", "dryingTime", "td"),
    14: ("rfidTagKeySource",),
}


class TestMigrationsThatChangeSpools(unittest.TestCase):
    def setUp(self):
        for model in MODELS:
            self.addCleanup(model.bind, model._meta.database)
        self.database = peewee.SqliteDatabase(":memory:")
        self.addCleanup(self.database.close)
        self.database.bind(MODELS)
        self.database.create_tables(MODELS)
        self.manager = DatabaseManager(logging.getLogger("test.oldSpools"), False)
        self.manager._database = self.database

    def _upgradeFrom(self, schemeVersion):
        PluginMetaDataModel.create(
            key=PluginMetaDataModel.KEY_DATABASE_SCHEME_VERSION, value=schemeVersion
        )
        self.database.execute_sql('DROP INDEX "spoolmodel_rfidTagKey"')
        for version, columns in ADDED_COLUMNS.items():
            if version > schemeVersion:
                for column in columns:
                    self.database.execute_sql(
                        f'ALTER TABLE spo_spoolmodel DROP COLUMN "{column}"'
                    )

        self.manager._upgradeDatabase(schemeVersion, CURRENT_DATABASE_SCHEME_VERSION)

        self.assertEqual(
            PluginMetaDataModel.get().value, str(CURRENT_DATABASE_SCHEME_VERSION)
        )

    def test_colorNamesGetTheirCapitals(self):
        for colorName in ("galaxy purple", "PLA-CF black", "Red", None):
            SpoolModel.create(colorName=colorName)

        self._upgradeFrom(12)

        self.assertEqual(
            [spool.colorName for spool in SpoolModel.select()],
            ["Galaxy Purple", "PLA-CF Black", "Red", None],
        )

    def test_theRemainingWeightIsCalculated(self):
        SpoolModel.create(displayName="used", totalWeight=1000, usedWeight=250)
        SpoolModel.create(displayName="unknown", remainingWeight=5)

        self._upgradeFrom(6)

        self.assertEqual(
            [spool.remainingWeight for spool in SpoolModel.select()], [750, 5]
        )


if __name__ == "__main__":
    unittest.main()
