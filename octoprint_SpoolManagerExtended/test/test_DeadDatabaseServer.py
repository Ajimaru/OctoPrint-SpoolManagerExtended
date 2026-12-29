"""Tests for a database server that does not answer, such as one that is switched off.

A request needs the database several times, and peewee lets one thread after the other
connect. Each of them waited for the whole time limit: the table took minutes, and the
question whether a print may start was only answered after 90 seconds.
"""

import contextlib
import logging
import socket
import sys
import threading
import unittest
from unittest import mock

import peewee

from octoprint_SpoolManagerExtended.DatabaseManager import MODELS, DatabaseManager

# The package has the class under the name of the module.
databaseModule = sys.modules[DatabaseManager.__module__]


class _ExternalDatabaseTestCase(unittest.TestCase):
    def setUp(self):
        for model in MODELS:
            self.addCleanup(model.bind, model._meta.database)
        self.settings = DatabaseManager.DatabaseSettings()
        self.settings.useExternal = True
        self.settings.type = "postgres"
        self.settings.host = "127.0.0.1"
        self.settings.name = self.settings.user = "spoolmanager"
        self.manager = DatabaseManager(logging.getLogger("test.deadServer"), False)
        self.manager._passMessageToClient = lambda *args: None
        self.manager.assignNewDatabaseSettings(self.settings)

    def _replace(self, target, name, replacement):
        patcher = mock.patch.object(target, name, replacement)
        patcher.start()
        self.addCleanup(patcher.stop)


class TestPause(_ExternalDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.now = 1000.0
        self.attempts = 0
        self.secondsUntilItFails = 10
        self._replace(databaseModule, "monotonic", lambda: self.now)
        self._replace(peewee.PostgresqlDatabase, "_connect", self._connectOfTheDriver)

    def _connectOfTheDriver(self):
        self.attempts += 1
        if self.secondsUntilItFails is None:
            return mock.Mock(server_version=170000)
        self.now += self.secondsUntilItFails
        raise peewee.OperationalError("timeout expired")

    def _reason(self):
        # why the connection failed, None if it did not
        try:
            self.manager.connectoToDatabase(sendErrorPopUp=False)
            message = self.manager.getCurrentErrorMessageDict()
            return message and message["message"]
        finally:
            self.manager.closeDatabase()

    def test_theServerIsLeftAloneForAWhile(self):
        for secondsLater, attempts in ((0, 1), (0, 1), (29, 1), (2, 2), (0, 2)):
            self.now += secondsLater

            self.assertEqual(
                self._reason(), "The database server did not answer in time."
            )

            self.assertEqual(self.attempts, attempts)

    def test_aServerThatRefusesIsAskedAgainAtOnce(self):
        # such as one that is starting
        self.secondsUntilItFails = 0.01
        self.assertIsNotNone(self._reason())
        self.secondsUntilItFails = None
        self.now += 0.1

        self.assertIsNone(self._reason())

    def test_aWorkingConnectionTestEndsThePause(self):
        self.assertIsNotNone(self._reason())
        self.secondsUntilItFails = None

        with self.manager._separateDatabase(self.settings):
            pass

        self.assertIsNone(self._reason())


class TestRequestsAtTheSameTime(_ExternalDatabaseTestCase):
    # psycopg2 waits for whole seconds only, and never less than two
    LIMITS = {"CONNECT_TIMEOUT": 2, "READ_TIMEOUT": 1}

    def test_onlyOneOfThemWaitsForTheServer(self):
        for databaseType in ("mysql", "postgres"):
            with (
                self.subTest(databaseType),
                mock.patch.multiple(databaseModule, **self.LIMITS),
                socket.create_server(("127.0.0.1", 0)) as silent,
            ):
                self.settings.type = databaseType
                self.settings.port = silent.getsockname()[1]
                threads = [
                    threading.Thread(target=self.manager.countAllSpools, daemon=True)
                    for _ in range(3)
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(20)

                connections = 0
                silent.setblocking(False)
                with contextlib.suppress(BlockingIOError):
                    while True:
                        silent.accept()[0].close()
                        connections += 1
                self.assertEqual(connections, 1)


if __name__ == "__main__":
    unittest.main()
