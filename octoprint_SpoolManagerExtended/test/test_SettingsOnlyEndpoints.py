# The endpoints behind the settings dialog (connection tests, Storage tab, legacy
# migration) need OctoPrint's settings permission: a logged-in user without it gets 403
# before anything is read, written or contacted.
#
# Run with:  python -m pytest --import-mode=importlib \
#                octoprint_SpoolManagerExtended/test/test_SettingsOnlyEndpoints.py

import unittest
from unittest import mock

import flask

from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI

# endpoint name -> positional arguments of its URL rule
SETTINGS_ONLY_ENDPOINTS = {
    "testOctoScaleConnection": (),
    "testDatabaseConnection": (),
    "importSpoolData": (),
    "downloadDatabase": (),
    "createDatabaseBackup": (),
    "downloadDatabaseBackup": (),
    "createImportBackup": (),
    "exportDatabaseDump": (),
    "importDatabaseDump": (),
    "importDatabaseFile": (),
    "deleteDatabase": ("external",),
    "copyDatabase": (),
    "loadDatabaseMetaData": (),
    "upgradeDatabaseScheme": (),
    "migrateFromLegacySpoolManager": (),
    "legacyDatabasePreview": (),
    "legacySettingsComparison": (),
    "applyLegacySettings": (),
    "undoLegacyMigration": ("database",),
}

_app = flask.Flask(__name__)


class TestSettingsOnlyEndpoints(unittest.TestCase):
    def setUp(self):
        permissions = mock.patch(
            "octoprint_SpoolManagerExtended.api.SpoolManagerAPI.Permissions"
        )
        self.addCleanup(permissions.stop)
        self.permissions = permissions.start()

    def test_rejectedWithoutSettingsPermission(self):
        self.permissions.SETTINGS.can.return_value = False
        for name, args in SETTINGS_ONLY_ENDPOINTS.items():
            with self.subTest(endpoint=name):
                # @no_firstrun_access needs OctoPrint's settings singleton - unwrap it.
                endpoint = getattr(SpoolManagerAPI, name).__wrapped__
                plugin = mock.MagicMock()
                with _app.test_request_context(
                    "/", method="PUT", json={"octoScaleUrl": "http://192.0.2.1"}
                ):
                    response = endpoint(plugin, *args)

                self.assertEqual(response, ("Insufficient rights", 403))
                self.assertEqual(plugin.mock_calls, [])


if __name__ == "__main__":
    unittest.main()
